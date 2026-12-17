'use client';
import { useState, useEffect, useRef, type FormEvent } from 'react';
import Link from 'next/link';
import type { RouteDefinition } from '@/config/routes';
import { routeHref } from '@/config/routes';
import type {
  DocumentItem,
  RouteParams,
  StudentTutorWorkspaceData,
  TutorConversation,
  TutorMessage,
  TutorMode,
  WorkspaceData,
} from '@/lib/domain';
import type { ClassSourcePreview } from '@/lib/document-preview';
import { adapter } from '@/lib/data';
import { draftStore, getTutorDraft, setTutorDraft } from '@/lib/draft-store';
import { useSession } from '@/components/session-provider';
import { StatePanel, Icon, Dialog, useUnsavedChanges } from '@/components/ui';
import { formatDateTimeVi } from '@/lib/format';
import { ApiError, errorMessage } from '@/lib/api/errors';
import { stopTutorStream } from '../stop-stream';
import {
  applyCompletedTurn,
  buildCitationReaderHref,
  collapseWhitespace,
  formatConversationPreview,
  groupMessageCitations,
  isPreviewableCitation,
  makeConversationTitle,
  mergeServerConversations,
  replaceConversationMessages,
  type GroupedCitation,
} from '../tutor-state';
import { TutorMessageContent } from '../components/tutor-message-content';
import { CitationExcerpt, FIGURE_READING_LABEL, TutorFigures, isFigureReading } from '../components/tutor-figures';
import {
  TutorDocumentPreviewPane,
  type TutorPreviewTarget,
} from '../components/tutor-document-preview-pane';
import '../tutor.css';

type Props = {
  route: RouteDefinition;
  data: WorkspaceData | null;
  params: RouteParams;
  reload(): void;
};

const STARTER_PROMPTS = [
  'Tóm tắt kiến thức trọng tâm trong tài liệu lớp',
  'Hướng dẫn mình hiểu khái niệm chính từng bước',
  'Cho ví dụ minh họa và cách làm bài tập mẫu',
];

export function StudentTutorWorkspace({ data, params, reload }: Props) {
  const { user } = useSession();
  const userId = user?.id ?? 'anon';
  const tutorData: StudentTutorWorkspaceData | undefined = data?.kind === 'ready' ? data.tutorWorkspace : undefined;
  const activeClassId = params.classId ?? tutorData?.classSummary.id ?? '';
  const scopeId = `${userId}:${activeClassId}`;

  const [selectedConvId, setSelectedConvId] = useState<string | null>(null);
  const [mode, setMode] = useState<TutorMode>(() => {
    return params.mode === 'QUICK_QA' ? 'QUICK_QA' : 'STEP_BY_STEP';
  });
  const [inputContent, setInputContent] = useState('');
  const [isStreaming, setIsStreaming] = useState(false);
  const [stoppingGeneration, setStoppingGeneration] = useState<number | null>(null);
  const [streamingContent, setStreamingContent] = useState<string | null>(null);
  const [streamingStage, setStreamingStage] = useState<'retrieving' | 'generating' | 'locating' | null>(null);
  const [pendingUserMessage, setPendingUserMessage] = useState<TutorMessage | null>(null);
  const [loadingConvId, setLoadingConvId] = useState<string | null>(null);
  const [editingConvId, setEditingConvId] = useState<string | null>(null);
  const [editingTitle, setEditingTitle] = useState('');
  const [renamingConvId, setRenamingConvId] = useState<string | null>(null);
  const [deleteCandidate, setDeleteCandidate] = useState<TutorConversation | null>(null);
  const [deletingConvId, setDeletingConvId] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [isDrawerHistoryOpen, setIsDrawerHistoryOpen] = useState(false);
  const [isDrawerCitationsOpen, setIsDrawerCitationsOpen] = useState(false);
  const [showHistoryDesktop, setShowHistoryDesktop] = useState(true);
  const [showCitationsDesktop, setShowCitationsDesktop] = useState(false);
  const [previewTarget, setPreviewTarget] = useState<TutorPreviewTarget | null>(null);
  const [liveClassDocuments, setLiveClassDocuments] = useState<DocumentItem[] | null>(null);
  const [isPreviewWide, setIsPreviewWide] = useState(false);
  const [rightPanelTab, setRightPanelTab] = useState<'citations' | 'documents' | 'notes'>('citations');
  const [copiedMsgId, setCopiedMsgId] = useState<string | null>(null);
  const [showScrollToBottom, setShowScrollToBottom] = useState(false);
  const [isCompactViewport, setIsCompactViewport] = useState(false);
  const [convStore, setConvStore] = useState<{
    scopeId: string;
    seeded: boolean;
    items: TutorConversation[];
  }>({
    scopeId: '',
    seeded: false,
    items: [],
  });

  const activeStreamRef = useRef<{
    classId: string;
    convId: string;
    generation: number;
    controller: AbortController;
    stopRequested?: boolean;
  } | null>(null);
  const isStopping = stoppingGeneration !== null && activeStreamRef.current?.generation === stoppingGeneration;
  useUnsavedChanges(Boolean(inputContent.trim()) || isStreaming, { queryKeys: ['conversationId', 'compose', 'mode'] });
  const generationRef = useRef(0);
  const synchronizedUrlRef = useRef<string | null>(null);
  const scopeIdRef = useRef(scopeId);
  scopeIdRef.current = scopeId;
  const identityRef = useRef('');
  identityRef.current = JSON.stringify([userId, activeClassId, selectedConvId]);

  const loadedConvIdsRef = useRef<Set<string>>(new Set());
  const failedLoadConvIdsRef = useRef<Set<string>>(new Set());
  const loadMessagesAbortRef = useRef<{ convId: string; controller: AbortController } | null>(null);
  const lastTutorDataRef = useRef<StudentTutorWorkspaceData | undefined>(undefined);
  const streamContainerRef = useRef<HTMLDivElement | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const workspaceRootRef = useRef<HTMLDivElement | null>(null);
  const previewCacheRef = useRef<Map<string, ClassSourcePreview>>(new Map());
  const pdfUrlCacheRef = useRef<Map<string, string>>(new Map());
  const copyTimerRef = useRef<number | null>(null);
  const instantScrollRef = useRef(true);
  const prevLoadingConvIdRef = useRef<string | null>(null);
  const prevSelectedConvIdRef = useRef<string | null>(null);
  const lastActivityRef = useRef<number>(Date.now());
  const lastDocSyncRef = useRef<number>(0);
  const docSyncAbortRef = useRef<AbortController | null>(null);
  const syncClassDocumentsRef = useRef<(force?: boolean) => void>(() => {});
  const renameCancelledRef = useRef(false);

  // Sync local conversation store with initial/reloaded server workspace data while preserving loaded threads.
  useEffect(() => {
    if (convStore.scopeId !== scopeId) {
      loadMessagesAbortRef.current?.controller.abort();
      loadMessagesAbortRef.current = null;
      loadedConvIdsRef.current = new Set();
      failedLoadConvIdsRef.current = new Set();
      setLoadingConvId(null);
      setStreamingStage(null);
      setPendingUserMessage(null);
      setActionError(null);
      setPreviewTarget(null);
      setLiveClassDocuments(tutorData?.classDocuments ?? null);
      setShowScrollToBottom(false);
      instantScrollRef.current = true;
      if (tutorData) {
        for (const conv of tutorData.conversations) {
          if (conv.id === tutorData.activeConversationId || conv.messages.length > 0) {
            loadedConvIdsRef.current.add(conv.id);
          }
        }
        lastTutorDataRef.current = tutorData;
        setConvStore({
          scopeId,
          seeded: true,
          items: tutorData.conversations.map(c => ({
            ...c,
            preview: formatConversationPreview(c.preview || c.messages.at(-1)?.content || ''),
          })),
        });
      } else {
        lastTutorDataRef.current = undefined;
        setConvStore({ scopeId, seeded: false, items: [] });
      }
      return;
    }

    if (!tutorData || tutorData === lastTutorDataRef.current) return;
    lastTutorDataRef.current = tutorData;
    setLiveClassDocuments(tutorData.classDocuments ?? []);

    for (const conv of tutorData.conversations) {
      if (conv.id === tutorData.activeConversationId || conv.messages.length > 0) {
        loadedConvIdsRef.current.add(conv.id);
      }
    }

    setConvStore(prev => {
      if (prev.scopeId !== scopeId) return prev;
      if (!prev.seeded) {
        return {
          scopeId,
          seeded: true,
          items: tutorData.conversations.map(c => ({
            ...c,
            preview: formatConversationPreview(c.preview || c.messages.at(-1)?.content || ''),
          })),
        };
      }
      return {
        scopeId,
        seeded: true,
        items: mergeServerConversations(
          prev.items,
          tutorData.conversations,
          loadedConvIdsRef.current,
          activeStreamRef.current?.convId ?? null,
        ),
      };
    });
  }, [scopeId, tutorData, convStore.scopeId]);

  const conversations: TutorConversation[] =
    tutorData && (convStore.scopeId !== scopeId || !convStore.seeded)
      ? tutorData.conversations
      : convStore.items;

  // Synchronize initial active conversation with safe URL conversationId
  const explicitUnknownId = Boolean(
    params.conversationId &&
      tutorData &&
      activeStreamRef.current?.convId !== params.conversationId &&
      !conversations.some(c => c.id === params.conversationId),
  );

  useEffect(() => {
    const selection = JSON.stringify([userId, activeClassId, params.compose === 'new', params.conversationId ?? null]);
    const previous = synchronizedUrlRef.current;
    if (previous !== selection) {
      synchronizedUrlRef.current = selection;
      const stream = activeStreamRef.current;
      // A freshly created conversation updates its own URL. This ACK must not be
      // mistaken for the user's Back/Forward or another conversation selection.
      const ownCreation = params.compose !== 'new' && !!params.conversationId && stream?.convId === params.conversationId;
      if (previous !== null && stream && !ownCreation) {
        generationRef.current++;
        stream.controller.abort();
        activeStreamRef.current = null;
        setIsStreaming(false);
        setStreamingContent(null);
        setPendingUserMessage(null);
      }
      if (params.compose === 'new') setSelectedConvId(null);
      else if (params.conversationId) setSelectedConvId(params.conversationId);
      else setSelectedConvId(tutorData?.activeConversationId ?? tutorData?.conversations[0]?.id ?? null);
    } else if (params.compose !== 'new' && !params.conversationId && tutorData?.conversations.length) {
      setSelectedConvId(current => current ?? tutorData.activeConversationId ?? tutorData.conversations[0].id);
    }
  }, [userId, activeClassId, params.compose, params.conversationId, tutorData]);

  // Lazily fetch messages in place when selecting another conversation from the sidebar or Back/Forward.
  useEffect(() => {
    if (!activeClassId || !selectedConvId || !tutorData || tutorData.isOfficialAssessmentActive) return;
    const targetConv = conversations.find(c => c.id === selectedConvId);
    if (!targetConv) return;
    if (loadedConvIdsRef.current.has(selectedConvId) || failedLoadConvIdsRef.current.has(selectedConvId)) return;
    if (activeStreamRef.current?.convId === selectedConvId) return;

    const listMessages = adapter.tutor.listMessages;
    if (!listMessages) {
      loadedConvIdsRef.current.add(selectedConvId);
      return;
    }

    if (loadMessagesAbortRef.current?.convId === selectedConvId) return;

    loadMessagesAbortRef.current?.controller.abort();
    const controller = new AbortController();
    loadMessagesAbortRef.current = { convId: selectedConvId, controller };
    setLoadingConvId(selectedConvId);

    const capturedScopeId = scopeId;
    const capturedClassId = activeClassId;
    const capturedConvId = selectedConvId;

    void listMessages(capturedClassId, capturedConvId, controller.signal)
      .then(messages => {
        if (controller.signal.aborted || scopeIdRef.current !== capturedScopeId) return;
        failedLoadConvIdsRef.current.delete(capturedConvId);
        loadedConvIdsRef.current.add(capturedConvId);
        setConvStore(prev => {
          if (prev.scopeId !== capturedScopeId) return prev;
          return {
            ...prev,
            items: replaceConversationMessages(prev.items, capturedConvId, messages),
          };
        });
      })
      .catch(err => {
        if (controller.signal.aborted || scopeIdRef.current !== capturedScopeId) return;
        failedLoadConvIdsRef.current.add(capturedConvId);
        setActionError(errorMessage(err));
        if (
          err instanceof ApiError &&
          (err.code === 'ASSESSMENT_LOCK_ACTIVE' || err.code === 'ASSESSMENT_LOCKED' || err.status === 403)
        ) {
          reload();
        }
      })
      .finally(() => {
        if (loadMessagesAbortRef.current?.controller === controller) {
          loadMessagesAbortRef.current = null;
          setLoadingConvId(current => (current === capturedConvId ? null : current));
        }
      });
  }, [activeClassId, selectedConvId, tutorData, scopeId, conversations]);

  // Handle switching conversations with its own draft or empty, no carry-over
  const handleSelectConv = (convId: string) => {
    if (selectedConvId === convId) return;
    generationRef.current++;
    if (activeStreamRef.current && activeStreamRef.current.convId !== convId) {
      activeStreamRef.current.controller.abort();
      activeStreamRef.current = null;
      setIsStreaming(false);
      setStreamingContent(null);
      setPendingUserMessage(null);
    }
    setActionError(null);
    failedLoadConvIdsRef.current.delete(convId);
    instantScrollRef.current = true;
    setSelectedConvId(convId);
    if (typeof window !== 'undefined') {
      const url = new URL(window.location.href);
      url.searchParams.delete('compose');
      url.searchParams.set('conversationId', convId);
      window.history.replaceState(null, '', url.toString());
    }
    if (activeClassId) {
      const saved = getTutorDraft(userId, activeClassId, convId);
      setInputContent(saved ?? '');
    } else {
      setInputContent('');
    }
  };

  const handleStartRenameConv = (conv: TutorConversation) => {
    renameCancelledRef.current = false;
    setEditingConvId(conv.id);
    setEditingTitle(conv.title);
    setActionError(null);
  };

  const handleCancelRenameConv = () => {
    renameCancelledRef.current = true;
    setEditingConvId(null);
    setEditingTitle('');
  };

  const handleCommitRenameConv = async (conv: TutorConversation) => {
    if (renameCancelledRef.current) {
      renameCancelledRef.current = false;
      return;
    }
    const renameConv = adapter.tutor.renameConversation;
    const nextTitle = collapseWhitespace(editingTitle);
    setEditingConvId(null);
    setEditingTitle('');
    if (!renameConv || !activeClassId || !nextTitle || nextTitle === conv.title) {
      return;
    }
    const previousTitle = conv.title;
    const capturedScopeId = scopeId;
    setRenamingConvId(conv.id);
    setActionError(null);
    setConvStore(prev => {
      if (prev.scopeId !== capturedScopeId) return prev;
      return {
        ...prev,
        seeded: true,
        items: prev.items.map(item => (item.id === conv.id ? { ...item, title: nextTitle } : item)),
      };
    });
    try {
      const updated = await renameConv(activeClassId, conv.id, nextTitle);
      if (scopeIdRef.current !== capturedScopeId) return;
      setConvStore(prev => {
        if (prev.scopeId !== capturedScopeId) return prev;
        return {
          ...prev,
          items: prev.items.map(item =>
            item.id === conv.id ? { ...item, title: updated.title, updatedAt: updated.updatedAt } : item,
          ),
        };
      });
    } catch (err) {
      if (scopeIdRef.current !== capturedScopeId) return;
      setConvStore(prev => {
        if (prev.scopeId !== capturedScopeId) return prev;
        return {
          ...prev,
          items: prev.items.map(item => (item.id === conv.id ? { ...item, title: previousTitle } : item)),
        };
      });
      setActionError(errorMessage(err));
    } finally {
      setRenamingConvId(current => (current === conv.id ? null : current));
    }
  };

  const handleConfirmDeleteConv = async () => {
    const target = deleteCandidate;
    const deleteConv = adapter.tutor.deleteConversation;
    if (!target || !activeClassId || !deleteConv || deletingConvId) return;
    setDeletingConvId(target.id);
    setActionError(null);
    const capturedScopeId = scopeId;
    try {
      if (activeStreamRef.current?.convId === target.id) {
        generationRef.current++;
        activeStreamRef.current.controller.abort();
        activeStreamRef.current = null;
        setIsStreaming(false);
        setStreamingContent(null);
        setStreamingStage(null);
        setPendingUserMessage(null);
      }
      await deleteConv(activeClassId, target.id);
      if (scopeIdRef.current !== capturedScopeId) return;
      loadedConvIdsRef.current.delete(target.id);
      setTutorDraft(userId, activeClassId, target.id, '');
      const remaining = conversations.filter(c => c.id !== target.id);
      setConvStore(prev => {
        if (prev.scopeId !== capturedScopeId) return prev;
        return {
          ...prev,
          seeded: true,
          items: prev.items.filter(c => c.id !== target.id),
        };
      });
      if (selectedConvId === target.id) {
        const nextConv = remaining[0] ?? null;
        instantScrollRef.current = true;
        setSelectedConvId(nextConv?.id ?? null);
        if (typeof window !== 'undefined') {
          const url = new URL(window.location.href);
          if (nextConv) {
            url.searchParams.delete('compose');
            url.searchParams.set('conversationId', nextConv.id);
          } else {
            url.searchParams.delete('conversationId');
            url.searchParams.set('compose', 'new');
          }
          window.history.replaceState(null, '', url.toString());
        }
        setInputContent(nextConv ? (getTutorDraft(userId, activeClassId, nextConv.id) ?? '') : '');
      }
      setDeleteCandidate(null);
    } catch (err) {
      if (scopeIdRef.current !== capturedScopeId) return;
      setActionError(errorMessage(err));
    } finally {
      setDeletingConvId(current => (current === target.id ? null : current));
    }
  };

  // Silently sync class documents in-place (no F5 needed) while keeping 0 idle traffic when tab is hidden or inactive.
  useEffect(() => {
    const fetchClassDocs = adapter.document.listClassDocuments;
    if (!activeClassId || !fetchClassDocs || tutorData?.isOfficialAssessmentActive) {
      syncClassDocumentsRef.current = () => {};
      return;
    }

    const capturedScopeId = scopeId;
    const capturedClassId = activeClassId;
    const IDLE_FREEZE_MS = 3 * 60 * 1000;
    const MIN_SYNC_GAP_MS = 5000;
    const ACTIVE_POLL_MS = 20_000;

    const runSync = (force = false) => {
      if (scopeIdRef.current !== capturedScopeId) return;
      if (typeof document !== 'undefined' && document.visibilityState !== 'visible') return;
      const now = Date.now();
      if (!force && now - lastDocSyncRef.current < MIN_SYNC_GAP_MS) return;
      lastDocSyncRef.current = now;

      docSyncAbortRef.current?.abort();
      const controller = new AbortController();
      docSyncAbortRef.current = controller;

      void fetchClassDocs(capturedClassId, controller.signal)
        .then(docs => {
          if (controller.signal.aborted || scopeIdRef.current !== capturedScopeId) return;
          setLiveClassDocuments(docs);
          setPreviewTarget(current => {
            if (!current || current.classId !== capturedClassId) return current;
            const updated = docs.find(d => d.id.toLowerCase() === current.documentId.toLowerCase());
            if (!updated) return null;
            const nextVersionId = updated.activeVersionId ?? current.versionId;
            const nextVersion = updated.currentVersion ?? current.version;
            if (nextVersionId === current.versionId && nextVersion === current.version && updated.title === current.documentTitle) {
              return current;
            }
            return {
              ...current,
              documentTitle: updated.title,
              versionId: nextVersionId,
              version: nextVersion,
              format: updated.format ?? current.format,
            };
          });
        })
        .catch(() => {
          // Silent background sync: ignore transient network errors and keep current view intact.
        });
    };

    syncClassDocumentsRef.current = runSync;

    const markActive = () => {
      lastActivityRef.current = Date.now();
    };
    const handleFocusOrVisible = () => {
      markActive();
      if (typeof document === 'undefined' || document.visibilityState === 'visible') {
        runSync(false);
      }
    };

    window.addEventListener('pointerdown', markActive, { passive: true });
    window.addEventListener('keydown', markActive, { passive: true });
    window.addEventListener('focus', handleFocusOrVisible);
    document.addEventListener('visibilitychange', handleFocusOrVisible);

    const timer = window.setInterval(() => {
      if (document.visibilityState !== 'visible') return;
      if (activeStreamRef.current) return;
      if (Date.now() - lastActivityRef.current > IDLE_FREEZE_MS) return;
      runSync(false);
    }, ACTIVE_POLL_MS);

    return () => {
      docSyncAbortRef.current?.abort();
      window.clearInterval(timer);
      window.removeEventListener('pointerdown', markActive);
      window.removeEventListener('keydown', markActive);
      window.removeEventListener('focus', handleFocusOrVisible);
      document.removeEventListener('visibilitychange', handleFocusOrVisible);
    };
  }, [activeClassId, scopeId, tutorData?.isOfficialAssessmentActive]);

  // Restore draft when activeClassId, selectedConvId, or userId changes
  useEffect(() => {
    if (activeClassId) {
      const convId = selectedConvId ?? 'new';
      const saved = getTutorDraft(userId, activeClassId, convId);
      setInputContent(saved ?? '');
    }
  }, [activeClassId, selectedConvId, userId]);

  // Auto-grow composer textarea between 1 row and 132px
  useEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = 'auto';
    const nextHeight = Math.min(Math.max(el.scrollHeight, 38), 132);
    el.style.height = `${nextHeight}px`;
  }, [inputContent]);

  // Persist input to draftStore on change
  const handleInputChange = (val: string) => {
    setInputContent(val);
    if (activeClassId) {
      setTutorDraft(userId, activeClassId, val, selectedConvId ?? 'new');
    }
  };

  useEffect(() => {
    if (tutorData?.isOfficialAssessmentActive && activeStreamRef.current) {
      generationRef.current++;
      activeStreamRef.current.controller.abort();
      activeStreamRef.current = null;
      setIsStreaming(false);
      setStreamingContent(null);
      setPendingUserMessage(null);
    }
  }, [tutorData?.isOfficialAssessmentActive]);

  // Native Back/Forward and URL changes also invalidate the previous stream.
  useEffect(() => {
    const stream = activeStreamRef.current;
    if (stream && (stream.classId !== activeClassId || (stream.convId && stream.convId !== selectedConvId))) {
      generationRef.current++;
      stream.controller.abort();
      activeStreamRef.current = null;
      setIsStreaming(false);
      setStreamingContent(null);
      setPendingUserMessage(null);
    }
  }, [userId, activeClassId, selectedConvId]);

  // Track container width so document preview switches cleanly between desktop split pane and compact dialog.
  useEffect(() => {
    const el = workspaceRootRef.current;
    if (!el || typeof ResizeObserver === 'undefined') return;
    const update = () => {
      setIsCompactViewport(el.clientWidth > 0 && el.clientWidth <= 860);
    };
    update();
    const observer = new ResizeObserver(update);
    observer.observe(el);
    return () => observer.disconnect();
  }, [data?.kind]);

  // Cancel in-flight streams, fetches, and cached PDF object URLs on unmount only
  useEffect(() => {
    const urlCache = pdfUrlCacheRef.current;
    const docCache = previewCacheRef.current;
    return () => {
      generationRef.current++;
      if (activeStreamRef.current) {
        activeStreamRef.current.controller.abort();
        activeStreamRef.current = null;
      }
      if (loadMessagesAbortRef.current) {
        loadMessagesAbortRef.current.controller.abort();
        loadMessagesAbortRef.current = null;
      }
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
      }
      for (const url of urlCache.values()) {
        URL.revokeObjectURL(url);
      }
      urlCache.clear();
      docCache.clear();
    };
  }, []);

  const activeConv: TutorConversation | undefined = conversations.find(c => c.id === selectedConvId);
  const streamMsgCount = activeConv?.messages.length ?? 0;

  // Auto-scroll transcript to the newest message cleanly without overriding manual scroll-up during streaming chunks.
  useEffect(() => {
    const el = streamContainerRef.current;
    if (!el) return;

    const convChanged = prevSelectedConvIdRef.current !== selectedConvId;
    const finishedLoadingConv =
      prevLoadingConvIdRef.current !== null &&
      prevLoadingConvIdRef.current === selectedConvId &&
      loadingConvId === null;

    prevSelectedConvIdRef.current = selectedConvId;
    prevLoadingConvIdRef.current = loadingConvId;

    if (convChanged || finishedLoadingConv || instantScrollRef.current) {
      instantScrollRef.current = false;
      el.scrollTo({ top: el.scrollHeight, behavior: 'auto' });
      return;
    }

    const distanceFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight;
    if (distanceFromBottom <= 160 || pendingUserMessage !== null) {
      el.scrollTo({ top: el.scrollHeight, behavior: 'smooth' });
    }
  }, [selectedConvId, loadingConvId, streamMsgCount, pendingUserMessage, isStreaming, streamingContent]);

  if (!data) {
    return <StatePanel busy title="Đang tải không gian Trợ lý AI Lumi…" />;
  }

  if (data.kind === 'unavailable') {
    return (
      <StatePanel title="Trợ lý AI chưa sẵn sàng" message={data.message}>
        <button type="button" className="button" onClick={reload}>
          Thử lại
        </button>
      </StatePanel>
    );
  }

  if (data.kind === 'empty' || !tutorData) {
    return (
      <StatePanel
        title="Không có dữ liệu trợ lý"
        message={data.kind === 'empty' ? data.message : 'Dữ liệu trợ lý không khả dụng.'}
      />
    );
  }

  const isAssessmentLocked = tutorData.isOfficialAssessmentActive;
  const classDocuments: DocumentItem[] = liveClassDocuments ?? tutorData.classDocuments ?? [];
  const hasSources = liveClassDocuments !== null ? classDocuments.length > 0 : tutorData.classHasSources;

  // Derive citations from current assistant message or default
  const lastAssistantMsg = activeConv?.messages.filter(m => m.role === 'assistant').slice(-1)[0];
  const activeGroupedCitations = groupMessageCitations(lastAssistantMsg?.citations);
  const previewableSiblings = activeGroupedCitations.filter(g => isPreviewableCitation(g.primary));
  const activeStepSession = Boolean(
    lastAssistantMsg &&
      !lastAssistantMsg.isFailed &&
      !lastAssistantMsg.isStreaming &&
      lastAssistantMsg.stepState &&
      ['PLANNED', 'HINT', 'IN_PROGRESS'].includes(lastAssistantMsg.stepState),
  );

  const openCitationPreview = (group: GroupedCitation, allMessageGroups: GroupedCitation[]) => {
    if (!isPreviewableCitation(group.primary) || !activeClassId) return;
    const docMeta = classDocuments.find(
      d => d.id.toLowerCase() === group.primary.documentId.toLowerCase(),
    );
    const siblings = allMessageGroups.filter(g => isPreviewableCitation(g.primary));
    setPreviewTarget({
      classId: activeClassId,
      documentId: group.primary.documentId,
      documentTitle: group.primary.documentTitle,
      version: group.primary.version ?? docMeta?.currentVersion,
      versionId: docMeta?.activeVersionId,
      pageNumber: group.primary.pageNumber,
      // A figure reading is not printed text: open the page without searching for it.
      quote: isFigureReading(group.primary) ? undefined : (group.quotes[0] ?? group.primary.excerpt),
      quotes: isFigureReading(group.primary) ? [] : group.quotes,
      readerHref: group.primary.readerHref,
      format: docMeta?.format,
      siblings,
    });
    if (!isCompactViewport) {
      setShowHistoryDesktop(false);
      setShowCitationsDesktop(true);
    }
    setIsDrawerCitationsOpen(false);
  };

  const openDocumentPreview = (doc: DocumentItem) => {
    if (!activeClassId) return;
    const href =
      routeHref('s.reader', { classId: activeClassId, documentId: doc.id }) ??
      `/student/classes/${activeClassId}/documents/${doc.id}`;
    setPreviewTarget({
      classId: activeClassId,
      documentId: doc.id,
      documentTitle: doc.title,
      version: doc.currentVersion,
      versionId: doc.activeVersionId,
      pageNumber: 1,
      readerHref: href,
      format: doc.format,
      siblings: previewableSiblings,
    });
    if (!isCompactViewport) {
      setShowHistoryDesktop(false);
      setShowCitationsDesktop(true);
    }
    setIsDrawerCitationsOpen(false);
  };

  const handleCopyMessage = async (msgId: string, content: string) => {
    if (!content.trim() || typeof navigator === 'undefined' || !navigator.clipboard) return;
    try {
      await navigator.clipboard.writeText(content);
      setCopiedMsgId(msgId);
      if (copyTimerRef.current !== null) window.clearTimeout(copyTimerRef.current);
      copyTimerRef.current = window.setTimeout(() => {
        setCopiedMsgId(current => (current === msgId ? null : current));
      }, 1800);
    } catch {
      // Ignore clipboard permission denials in constrained browsers
    }
  };

  const handleAskFromPreview = (prompt: string) => {
    handleInputChange(prompt);
    if (isCompactViewport) setPreviewTarget(null);
    window.requestAnimationFrame(() => textareaRef.current?.focus());
  };

  const showPendingUserBubble = Boolean(
    isStreaming &&
      pendingUserMessage &&
      (!activeConv ||
        activeConv.id === pendingUserMessage.conversationId ||
        pendingUserMessage.conversationId === 'pending') &&
      !activeConv?.messages.some(m => m.id === pendingUserMessage.id),
  );

  const isLoadingSelectedConv = Boolean(
    selectedConvId && loadingConvId === selectedConvId && (!activeConv || activeConv.messages.length === 0),
  );

  const showEmptySplash = Boolean(
    !explicitUnknownId &&
      !isLoadingSelectedConv &&
      (!activeConv || activeConv.messages.length === 0) &&
      !showPendingUserBubble &&
      !isStreaming,
  );

  const refreshConvInPlace = async (targetConvId: string | null | undefined) => {
    const listMessages = adapter.tutor.listMessages;
    if (!targetConvId || !activeClassId || !listMessages) {
      reload();
      return;
    }
    const capturedScope = scopeId;
    try {
      const serverMessages = await listMessages(activeClassId, targetConvId);
      if (scopeIdRef.current !== capturedScope) return;
      loadedConvIdsRef.current.add(targetConvId);
      setConvStore(prev => {
        if (prev.scopeId !== capturedScope) return prev;
        return {
          ...prev,
          items: replaceConversationMessages(prev.items, targetConvId, serverMessages),
        };
      });
    } catch {
      reload();
    }
  };

  const handleOpenNewCompose = () => {
    if (isAssessmentLocked || !activeClassId) return;
    generationRef.current++;
    if (activeStreamRef.current) {
      activeStreamRef.current.controller.abort();
      activeStreamRef.current = null;
      setIsStreaming(false);
      setStreamingContent(null);
      setPendingUserMessage(null);
    }
    setActionError(null);
    setSelectedConvId(null);
    if (typeof window !== 'undefined') {
      const url = new URL(window.location.href);
      url.searchParams.delete('conversationId');
      url.searchParams.set('compose', 'new');
      window.history.pushState(null, '', url.toString());
    }
    const saved = getTutorDraft(userId, activeClassId, 'new');
    setInputContent(saved ?? '');
    textareaRef.current?.focus();
  };

  const handleSendMessage = async (
    e?: FormEvent,
    retryText?: string,
    isRetryMode?: boolean,
    retryUserMessageId?: string,
    operationOverride?: 'ASK' | 'CHECK' | 'HINT' | 'REVEAL',
  ) => {
    if (e) e.preventDefault();
    const operation = operationOverride ?? (activeStepSession && mode === 'STEP_BY_STEP' && !isRetryMode ? 'CHECK' : 'ASK');
    const effectiveMode = operation === 'ASK' ? mode : ('STEP_BY_STEP' as const);
    const requiresText = operation === 'ASK' || operation === 'CHECK';
    const contentToSend = (retryText ?? inputContent).trim();
    if ((requiresText && !contentToSend) || isAssessmentLocked || !activeClassId) return;
    if (isStreaming || activeStreamRef.current) return;
    const maxLength = effectiveMode === 'STEP_BY_STEP' ? (operation === 'CHECK' ? 500 : 600) : 2000;
    if (requiresText && adapter.source === 'live' && [...contentToSend].length > maxLength) {
      setActionError(`Câu hỏi ở chế độ này có tối đa ${maxLength} ký tự.`);
      return;
    }
    if (explicitUnknownId) {
      setActionError('Không thể gửi câu hỏi vào cuộc trò chuyện không tồn tại hoặc không có quyền truy cập.');
      return;
    }

    const generation = ++generationRef.current;
    const optimisticUserMsg: TutorMessage | null =
      requiresText && !isRetryMode
        ? {
            id: `pending-user-${generation}`,
            conversationId: selectedConvId ?? 'pending',
            role: 'user',
            content: contentToSend,
            timestamp: new Date().toISOString(),
          }
        : null;

    setActionError(null);
    setIsStreaming(true);
    setStreamingContent('');
    setStreamingStage(null);
    setPendingUserMessage(optimisticUserMsg);
    if (requiresText && !isRetryMode) {
      setInputContent('');
    }

    const controller = new AbortController();
    activeStreamRef.current = { classId: activeClassId, convId: selectedConvId ?? '', generation, controller };

    try {
      let targetConvId = selectedConvId;
      if (!targetConvId || !activeConv) {
        const created = await adapter.tutor.createConversation(
          activeClassId,
          makeConversationTitle(contentToSend),
        );
        if (controller.signal.aborted || generationRef.current !== generation) return;
        targetConvId = created.id;
        loadedConvIdsRef.current.add(created.id);
        setConvStore(prev => ({
          scopeId,
          seeded: true,
          items: [
            {
              ...created,
              preview: formatConversationPreview(contentToSend || created.preview),
              messages: created.messages ?? [],
            },
            ...prev.items.filter(c => c.id !== created.id),
          ],
        }));
        setSelectedConvId(created.id);
        if (optimisticUserMsg) {
          setPendingUserMessage(current =>
            current ? { ...current, conversationId: created.id } : current,
          );
        }
        if (typeof window !== 'undefined') {
          const url = new URL(window.location.href);
          url.searchParams.delete('compose');
          url.searchParams.set('conversationId', created.id);
          window.history.replaceState(null, '', url.toString());
        }
      }

      activeStreamRef.current = {
        classId: activeClassId,
        convId: targetConvId,
        generation,
        controller,
      };

      const finalMessage = await adapter.tutor.sendMessage({
        conversationId: targetConvId,
        classId: activeClassId,
        content: contentToSend,
        mode: effectiveMode,
        operation,
        isRetry: isRetryMode,
        retryUserMessageId,
        viewportDocumentId: previewTarget?.documentId,
        viewportPage: previewTarget?.pageNumber,
        onChunk: (chunk: string) => {
          if (activeStreamRef.current?.generation === generation) {
            setStreamingContent(chunk);
          }
        },
        onStatus: stage => {
          if (activeStreamRef.current?.generation === generation) {
            setStreamingStage(stage);
          }
        },
        signal: controller.signal,
      });

      if (activeStreamRef.current?.generation === generation) {
        if (requiresText) {
          draftStore.remove(`tutor:${userId}:${activeClassId}:${targetConvId}`);
          draftStore.remove(`tutor:${userId}:${activeClassId}:new`);
        }

        activeStreamRef.current = null;
        setIsStreaming(false);
        setStreamingContent(null);
        setStreamingStage(null);
        setPendingUserMessage(null);
        loadedConvIdsRef.current.add(targetConvId);

        setConvStore(prev => ({
          scopeId,
          seeded: true,
          items: applyCompletedTurn(prev.items, {
            conversationId: targetConvId,
            userMessage: optimisticUserMsg,
            assistantMessage: finalMessage,
          }),
        }));
        syncClassDocumentsRef.current(true);

        // Silently reconcile server message IDs (e.g. real user message UUIDs for retries) in the background.
        const listMessages = adapter.tutor.listMessages;
        if (listMessages) {
          const capturedScope = scopeId;
          const capturedClass = activeClassId;
          const capturedConv = targetConvId;
          void listMessages(capturedClass, capturedConv)
            .then(serverMessages => {
              if (scopeIdRef.current !== capturedScope) return;
              if (activeStreamRef.current?.convId === capturedConv) return;
              loadedConvIdsRef.current.add(capturedConv);
              setConvStore(prev => {
                if (prev.scopeId !== capturedScope) return prev;
                return {
                  ...prev,
                  items: replaceConversationMessages(prev.items, capturedConv, serverMessages),
                };
              });
            })
            .catch(() => {
              // The turn succeeded and is already displayed; ignore transient background sync failure.
            });
        }
      }
    } catch (err) {
      if (!controller.signal.aborted && generationRef.current === generation) {
        setPendingUserMessage(null);
        if (requiresText && !isRetryMode) {
          setInputContent(current => (current.trim() ? current : contentToSend));
        }
        setActionError(errorMessage(err));
        if (err instanceof ApiError && (err.code === 'ASSESSMENT_LOCK_ACTIVE' || err.code === 'ASSESSMENT_LOCKED' || err.status === 403)) {
          reload();
        }
      }
    } finally {
      if (activeStreamRef.current?.generation === generation) {
        activeStreamRef.current = null;
        setIsStreaming(false);
        setStreamingContent(null);
        setStreamingStage(null);
        setPendingUserMessage(null);
      }
    }
  };

  const handleStopStreaming = async () => {
    const stream = activeStreamRef.current;
    if (adapter.source === 'live' && stream?.convId) {
      if (stream.stopRequested) return;
      stream.stopRequested = true;
      setStoppingGeneration(stream.generation);
      const stoppedConvId = stream.convId;
      try {
        await adapter.tutor.stopStreaming(stoppedConvId);
        if (activeStreamRef.current === stream) {
          activeStreamRef.current = null;
          stream.controller.abort();
          setIsStreaming(false);
          setStreamingContent(null);
          setStreamingStage(null);
          setPendingUserMessage(null);
          setInputContent('');
          draftStore.remove(`tutor:${userId}:${activeClassId}:${stoppedConvId}`);
          draftStore.remove(`tutor:${userId}:${activeClassId}:new`);
          void refreshConvInPlace(stoppedConvId);
        }
      } catch (error) {
        if (activeStreamRef.current === stream) {
          stream.stopRequested = false;
          setActionError(errorMessage(error));
        }
      } finally {
        setStoppingGeneration(current => (current === stream.generation ? null : current));
      }
      return;
    }
    const targetConvId = stream?.convId || selectedConvId;
    const identity = identityRef.current;
    const generation = ++generationRef.current;
    const result = await stopTutorStream({
      conversationId: targetConvId,
      stopLocally() {
        stream?.controller.abort();
        if (activeStreamRef.current === stream) activeStreamRef.current = null;
        setIsStreaming(false);
        setStreamingContent(null);
        setStreamingStage(null);
        setPendingUserMessage(null);
      },
      stopRemote: conversationId => adapter.tutor.stopStreaming(conversationId),
      isCurrent: () => generationRef.current === generation && identityRef.current === identity,
    });
    if (result.kind === 'confirmed') void refreshConvInPlace(targetConvId);
    else if (result.kind === 'unconfirmed') setActionError(errorMessage(result.error));
  };

  const isDesktopSplitPreview = Boolean(previewTarget) && !isCompactViewport;
  const gridClassName = [
    'tutor-workspace-grid',
    !showHistoryDesktop ? 'is-history-collapsed' : '',
    !showCitationsDesktop && !isDesktopSplitPreview ? 'is-citations-collapsed' : '',
    isDesktopSplitPreview ? 'is-preview-open' : '',
    isDesktopSplitPreview && isPreviewWide ? 'is-preview-wide' : '',
  ]
    .filter(Boolean)
    .join(' ');

  return (
    <div className="tutor-workspace-root" ref={workspaceRootRef}>
      {/* Top Mobile Bar */}
      <div className="tutor-mobile-controls">
        <button
          type="button"
          className="button small secondary tutor-new-mobile"
          aria-label="Tạo cuộc trò chuyện mới"
          onClick={handleOpenNewCompose}
          disabled={isAssessmentLocked || isStreaming}
        >
          <Icon name="plus" />
          Cuộc trò chuyện mới
        </button>
        <button
          type="button"
          className="button small secondary tutor-history-toggle"
          onClick={() => setIsDrawerHistoryOpen(true)}
        >
          <Icon name="chat" />
          <span>Lịch sử ({conversations.length})</span>
        </button>
        <button
          type="button"
          className="button small secondary"
          onClick={() => setIsDrawerCitationsOpen(true)}
        >
          <Icon name="book" />
          <span>Căn cứ ({activeGroupedCitations.length})</span>
        </button>
      </div>

      <div className={gridClassName}>
        {/* Left Column: Conversation History */}
        <aside className="tutor-history-col card">
          <div className="history-col-header">
            <h3>Lịch sử hỏi đáp</h3>
            <button
              id="ux-new-conversation-btn"
              type="button"
              className="button small primary tutor-action-primary tutor-new-btn"
              onClick={handleOpenNewCompose}
              disabled={isAssessmentLocked}
              aria-label="Tạo cuộc trò chuyện mới"
            >
              <Icon name="plus" />
              <span>Mới</span>
            </button>
          </div>

          <nav className="history-conv-list" aria-label="Danh sách cuộc trò chuyện">
            {conversations.length === 0 ? (
              <p className="history-empty-note">Chưa có cuộc trò chuyện nào.</p>
            ) : (
              conversations.map(conv => {
                const previewText = collapseWhitespace(conv.preview);
                const canRename = Boolean(adapter.tutor.renameConversation);
                const canDelete = Boolean(adapter.tutor.deleteConversation);
                const isEditing = editingConvId === conv.id;
                return (
                  <div
                    key={conv.id}
                    className={`history-conv-row ${selectedConvId === conv.id ? 'active' : ''}`}
                  >
                    {isEditing ? (
                      <div className={`history-conv-item history-conv-editing ${selectedConvId === conv.id ? 'active' : ''}`}>
                        <input
                          type="text"
                          className="history-conv-rename-input"
                          value={editingTitle}
                          maxLength={200}
                          autoFocus
                          aria-label="Tên cuộc trò chuyện mới"
                          onFocus={event => event.currentTarget.select()}
                          onChange={event => setEditingTitle(event.target.value)}
                          onBlur={() => void handleCommitRenameConv(conv)}
                          onKeyDown={event => {
                            if (event.key === 'Enter') {
                              event.preventDefault();
                              event.currentTarget.blur();
                            } else if (event.key === 'Escape') {
                              event.preventDefault();
                              handleCancelRenameConv();
                            }
                          }}
                        />
                        {previewText && <span className="conv-preview">{previewText}</span>}
                        <span className="conv-timestamp">{formatDateTimeVi(conv.updatedAt)}</span>
                      </div>
                    ) : (
                      <button
                        type="button"
                        data-conv-id={conv.id}
                        aria-current={selectedConvId === conv.id ? 'true' : undefined}
                        className={`history-conv-item ${selectedConvId === conv.id ? 'active' : ''}`}
                        onClick={() => handleSelectConv(conv.id)}
                      >
                        <span className="conv-title" title={conv.title}>
                          {conv.title}
                        </span>
                        {previewText && <span className="conv-preview">{previewText}</span>}
                        <span className="conv-timestamp">{formatDateTimeVi(conv.updatedAt)}</span>
                      </button>
                    )}
                    {!isEditing && (canRename || canDelete) && (
                      <div className="history-conv-actions">
                        {canRename && (
                          <button
                            type="button"
                            className="history-conv-action-btn"
                            aria-label={`Đổi tên cuộc trò chuyện ${conv.title}`}
                            title="Đổi tên cuộc trò chuyện"
                            disabled={renamingConvId === conv.id || deletingConvId === conv.id}
                            onClick={() => handleStartRenameConv(conv)}
                          >
                            <Icon name="edit" />
                          </button>
                        )}
                        {canDelete && (
                          <button
                            type="button"
                            className="history-conv-action-btn history-conv-delete-btn"
                            aria-label={`Xóa cuộc trò chuyện ${conv.title}`}
                            title="Xóa cuộc trò chuyện"
                            disabled={deletingConvId === conv.id}
                            onClick={() => setDeleteCandidate(conv)}
                          >
                            <Icon name="trash" />
                          </button>
                        )}
                      </div>
                    )}
                  </div>
                );
              })
            )}
          </nav>
          <p className="tutor-privacy-note">Hội thoại riêng tư mặc định</p>
        </aside>

        {/* Center Column: Transcript & Composer */}
        <section className="tutor-chat-col card" aria-label="Khu vực trò chuyện với Lumi">
          {/* Compact Chat Top Bar */}
          <header className="tutor-chat-header">
            <div className="tutor-chat-header-left">
              <button
                type="button"
                className="tutor-panel-toggle tutor-desktop-only"
                aria-expanded={showHistoryDesktop}
                aria-label={showHistoryDesktop ? 'Ẩn lịch sử hỏi đáp' : 'Hiện lịch sử hỏi đáp'}
                title={showHistoryDesktop ? 'Ẩn lịch sử hỏi đáp' : 'Hiện lịch sử hỏi đáp'}
                onClick={() => setShowHistoryDesktop(v => !v)}
              >
                <Icon name={showHistoryDesktop ? 'chevronLeft' : 'list'} />
              </button>
              {!showHistoryDesktop && (
                <button
                  type="button"
                  className="tutor-panel-toggle tutor-desktop-only tutor-quick-new-btn"
                  onClick={handleOpenNewCompose}
                  disabled={isAssessmentLocked || isStreaming}
                  aria-label="Tạo cuộc trò chuyện mới"
                  title="Tạo cuộc trò chuyện mới"
                >
                  <Icon name="plus" />
                  <span className="tutor-toggle-label">Mới</span>
                </button>
              )}
              <div className="tutor-chat-title-wrap">
                <span className="tutor-chat-dot" aria-hidden="true" />
                <h2 className="tutor-chat-title" title={activeConv?.title ?? 'Cuộc trò chuyện mới'}>
                  {activeConv?.title ?? 'Cuộc trò chuyện mới'}
                </h2>
              </div>
            </div>

            <div className="tutor-chat-header-right">
              <div className="tutor-mode-segmented" role="group" aria-label="Chế độ giải đáp">
                <button
                  type="button"
                  aria-pressed={mode === 'STEP_BY_STEP'}
                  className={`tutor-mode-pill ${mode === 'STEP_BY_STEP' ? 'active' : ''}`}
                  onClick={() => setMode('STEP_BY_STEP')}
                  disabled={isAssessmentLocked || isStreaming || explicitUnknownId}
                >
                  Gợi ý từng bước
                </button>
                <button
                  type="button"
                  aria-pressed={mode === 'QUICK_QA'}
                  className={`tutor-mode-pill ${mode === 'QUICK_QA' ? 'active' : ''}`}
                  onClick={() => setMode('QUICK_QA')}
                  disabled={isAssessmentLocked || isStreaming || explicitUnknownId}
                >
                  Hỏi đáp nhanh
                </button>
              </div>

              <button
                type="button"
                className={`tutor-panel-toggle tutor-desktop-citations-toggle ${
                  isDesktopSplitPreview || showCitationsDesktop ? 'active' : ''
                }`}
                aria-expanded={isDesktopSplitPreview || showCitationsDesktop}
                aria-label={
                  isDesktopSplitPreview
                    ? 'Quay lại danh sách căn cứ'
                    : showCitationsDesktop
                    ? 'Ẩn căn cứ tài liệu'
                    : 'Hiện căn cứ tài liệu'
                }
                onClick={() => {
                  if (previewTarget) {
                    setPreviewTarget(null);
                    setShowCitationsDesktop(true);
                    setRightPanelTab('citations');
                  } else {
                    setShowCitationsDesktop(v => !v);
                  }
                }}
              >
                <Icon name="book" />
                <span className="tutor-toggle-label">
                  {isDesktopSplitPreview ? 'Căn cứ' : 'Căn cứ'}
                </span>
                {activeGroupedCitations.length > 0 && (
                  <span className="tutor-count-pill">{activeGroupedCitations.length}</span>
                )}
              </button>
            </div>
          </header>

          {/* Status & Lock Banners */}
          {(isAssessmentLocked || (!hasSources && !isAssessmentLocked) || actionError) && (
            <div className="tutor-chat-banners">
              {/* AI05: Official Assessment Lock State (Rule D6) */}
              {isAssessmentLocked && (
                <div className="tutor-lock-banner card" role="alert">
                  <div className="lock-banner-header">
                    <Icon name="lock" />
                    <strong>Khóa tương tác AI trong giờ kiểm tra chính thức</strong>
                  </div>
                  <p>
                    Bạn đang có lượt kiểm tra chính thức chưa kết thúc ({tutorData.assessmentTitle ?? 'Đang diễn ra'}). Hỏi Lumi tích hợp tạm tắt cho đến khi hệ thống xác nhận lượt làm đã kết thúc.
                  </p>
                  {tutorData.assessmentHref && (
                    <Link href={tutorData.assessmentHref} className="button small primary tutor-lock-action">
                      Đến bài kiểm tra
                    </Link>
                  )}
                </div>
              )}

              {/* AI01: No Sources Grounding Banner */}
              {!hasSources && !isAssessmentLocked && (
                <div className="notice-box info">
                  <Icon name="info" />
                  <span>
                    Lớp học chưa có tài liệu chia sẻ. Trợ lý Lumi chỉ sử dụng kiến thức ngoài tài liệu khi giáo viên bật tùy chọn tương ứng.
                  </span>
                </div>
              )}

              {actionError && (
                <p className="notice error tutor-action-error" role="alert">
                  {actionError}
                </p>
              )}
            </div>
          )}

          {/* Messages Transcript */}
          <div className="tutor-chat-stream-wrap">
            <div
              className="tutor-messages-stream"
              ref={streamContainerRef}
              onScroll={e => {
                const el = e.currentTarget;
                setShowScrollToBottom(el.scrollHeight - el.scrollTop - el.clientHeight > 240);
              }}
            >
              <div className="tutor-messages-inner">
              {explicitUnknownId ? (
                <div className="tutor-unknown-splash card" role="alert">
                  <div className="tutor-state-icon">
                    <Icon name="lock" />
                  </div>
                  <h3 className="tutor-unknown-title">
                    Cuộc trò chuyện không tồn tại hoặc không có quyền truy cập
                  </h3>
                  <p className="tutor-unknown-desc">
                    Mã cuộc trò chuyện ({selectedConvId}) không thuộc quyền sở hữu của bạn hoặc đã bị xóa. Vui lòng chọn một cuộc trò chuyện từ danh sách hoặc bắt đầu cuộc trò chuyện mới.
                  </p>
                  <button
                    type="button"
                    className="button secondary small"
                    onClick={() => {
                      setSelectedConvId(null);
                      if (typeof window !== 'undefined') {
                        const url = new URL(window.location.href);
                        url.searchParams.delete('conversationId');
                        window.history.replaceState(null, '', url.toString());
                      }
                    }}
                  >
                    Bỏ chọn mã trò chuyện này
                  </button>
                </div>
              ) : isLoadingSelectedConv ? (
                <div className="tutor-thread-loading" role="status" aria-live="polite">
                  <span className="loader" />
                  <span>Đang tải lịch sử hội thoại…</span>
                </div>
              ) : showEmptySplash ? (
                <div className="tutor-empty-splash">
                  <div className="tutor-sparkle-icon">
                    <Icon name="sparkles" />
                  </div>
                  <h3>Chào bạn, mình là Lumi!</h3>
                  <p>
                    Hãy nhập câu hỏi bên dưới để được hướng dẫn phương pháp giải từng bước dựa trên tài liệu bài học của lớp.
                  </p>
                  <div className="tutor-starter-prompts" role="group" aria-label="Gợi ý bắt đầu nhanh">
                    {STARTER_PROMPTS.map(prompt => (
                      <button
                        key={prompt}
                        type="button"
                        className="tutor-starter-chip"
                        disabled={isAssessmentLocked || isStreaming}
                        onClick={() => {
                          handleInputChange(prompt);
                          textareaRef.current?.focus();
                        }}
                      >
                        <Icon name="sparkles" />
                        <span>{prompt}</span>
                      </button>
                    ))}
                  </div>
                </div>
              ) : (
                <>
                  {(activeConv?.messages ?? []).map((msg, messageIndex) => {
                    const isAssistant = msg.role === 'assistant';
                    const msgGroups = isAssistant ? groupMessageCitations(msg.citations) : [];
                    return (
                      <div
                        key={msg.id}
                        className={`tutor-msg-wrapper ${isAssistant ? 'assistant' : 'student'}`}
                      >
                        <div className="msg-header">
                          {isAssistant && <span className="msg-avatar-badge" aria-hidden="true"><Icon name="sparkles" /></span>}
                          <strong>{isAssistant ? 'Trợ lý Lumi' : 'Bạn'}</strong>
                          {isAssistant && msg.stepNumber && (
                            <span className="step-badge">
                              Bước {msg.stepNumber}
                              {msg.totalSteps ? ` / ${msg.totalSteps}` : ''}
                            </span>
                          )}
                          <span className="msg-header-time">{formatDateTimeVi(msg.timestamp)}</span>
                          {isAssistant && !msg.isStreaming && msg.content.trim() && (
                            <button
                              type="button"
                              className={`msg-copy-btn ${copiedMsgId === msg.id ? 'copied' : ''}`}
                              onClick={() => void handleCopyMessage(msg.id, msg.content)}
                              aria-label="Sao chép nội dung trả lời"
                              title="Sao chép câu trả lời"
                            >
                              <Icon name={copiedMsgId === msg.id ? 'check' : 'clipboard'} />
                              <span>{copiedMsgId === msg.id ? 'Đã chép' : 'Chép'}</span>
                            </button>
                          )}
                        </div>

                        <div className="msg-bubble">
                          {isAssistant ? (
                            <>
                              {msg.claims && msg.claims.length > 0 ? (
                                <div className="tutor-claims-stack">
                                  {msg.claims.map((claim, claimIndex) =>
                                    claim.basis === 'general' ? (
                                      <div key={claimIndex} className="tutor-general-claim">
                                        <span className="tutor-general-badge">
                                          {claim.label || 'Kiến thức phổ thông chung (ngoài tài liệu lớp)'}
                                        </span>
                                        <TutorMessageContent content={claim.text} />
                                      </div>
                                    ) : claim.figureReading ? (
                                      <div key={claimIndex} className="tutor-figure-reading-claim">
                                        <span className="tutor-figure-reading-badge">
                                          {claim.label || FIGURE_READING_LABEL}
                                        </span>
                                        <TutorMessageContent content={claim.text} />
                                        <TutorFigures media={claim.media} />
                                      </div>
                                    ) : (
                                      <div key={claimIndex} className="tutor-source-claim">
                                        <TutorMessageContent content={claim.text} />
                                        <TutorFigures media={claim.media} />
                                      </div>
                                    ),
                                  )}
                                </div>
                              ) : (
                                <TutorMessageContent content={msg.content} />
                              )}
                              <TutorFigures media={msg.media} />
                              {msg.notice && msg.claims && msg.claims.length > 0 && (
                                <div className="tutor-partial-notice" role="note">
                                  {msg.notice}
                                </div>
                              )}
                              {msg.missingParts && msg.missingParts.length > 0 && (
                                <div className="tutor-missing-parts">
                                  <div className="tutor-missing-parts-title">
                                    Phần tài liệu lớp chưa có căn cứ:
                                  </div>
                                  <ul>
                                    {msg.missingParts.map((part, idx) => (
                                      <li key={idx}>{part}</li>
                                    ))}
                                  </ul>
                                </div>
                              )}
                            </>
                          ) : (
                            <div className="msg-content-text">{msg.content}</div>
                          )}

                          {/* AI04 Incomplete stopped indicator */}
                          {msg.isIncomplete && (
                            <div className="incomplete-indicator">
                              (Đã dừng phản hồi theo yêu cầu của học sinh)
                            </div>
                          )}

                          {/* Pedagogical Hint */}
                          {msg.pedagogicalHint && (
                            <div className="pedagogical-hint-box">
                              <Icon name="book" />
                              <TutorMessageContent content={msg.pedagogicalHint} />
                            </div>
                          )}

                          {/* AI03: Retry failed message button */}
                          {msg.isFailed && (
                            <div className="failed-retry-row">
                              <span className="failed-retry-note">Gặp lỗi trong quá trình xử lý câu hỏi.</span>
                              <button
                                type="button"
                                className="button small secondary"
                                onClick={() => {
                                  const previous = activeConv?.messages
                                    .slice(0, messageIndex)
                                    .reverse()
                                    .find(m => m.role === 'user');
                                  if (previous) {
                                    void handleSendMessage(undefined, previous.content, true, previous.id);
                                  }
                                }}
                                disabled={isStreaming || isAssessmentLocked}
                              >
                                Thử lại câu hỏi
                              </button>
                            </div>
                          )}

                          {/* Subtle collapsible Citations disclosure within bubble */}
                          {msgGroups.length > 0 && (
                            <details className="msg-citations-disclosure">
                              <summary className="msg-citations-summary">
                                <Icon name="file" />
                                <span>
                                  Nguồn tham khảo ({msgGroups.length})
                                </span>
                              </summary>
                              <div className="msg-citations-row">
                                {msgGroups.map(group => {
                                  const c = group.primary;
                                  if (!c.isAccessible) {
                                    return (
                                      <span
                                        key={group.key}
                                        className="citation-pill-link citation-pill-inaccessible"
                                        title="Tài liệu trích dẫn không còn khả dụng hoặc đã bị thu hồi"
                                      >
                                        <Icon name="file" />
                                        <span>
                                          {c.documentTitle} {c.locator ? `(${c.locator})` : ''} [Không khả dụng]
                                        </span>
                                      </span>
                                    );
                                  }
                                  if (isPreviewableCitation(c)) {
                                    const isActiveInPreview =
                                      previewTarget?.documentId === c.documentId &&
                                      (previewTarget.pageNumber ?? undefined) === (c.pageNumber ?? undefined);
                                    return (
                                      <button
                                        key={group.key}
                                        type="button"
                                        className={`citation-pill-link ${isActiveInPreview ? 'is-active' : ''}`}
                                        aria-pressed={isActiveInPreview}
                                        title={
                                          isFigureReading(c)
                                            ? `Xem hình trong ${c.documentTitle} bên cạnh (${FIGURE_READING_LABEL})`
                                            : group.quotes[0]
                                              ? `Xem bên phải: “${group.quotes[0]}”`
                                              : `Xem ${c.documentTitle} bên cạnh`
                                        }
                                        onClick={() => openCitationPreview(group, msgGroups)}
                                      >
                                        <Icon name="file" />
                                        <span>
                                          {c.documentTitle} {c.locator ? `(${c.locator})` : ''}
                                        </span>
                                        {group.count > 1 && (
                                          <span className="citation-pill-count" aria-label={`${group.count} trích dẫn`}>
                                            ×{group.count}
                                          </span>
                                        )}
                                      </button>
                                    );
                                  }
                                  return (
                                    <Link
                                      key={group.key}
                                      href={c.readerHref}
                                      className="citation-pill-link"
                                      title={isFigureReading(c) ? FIGURE_READING_LABEL : c.excerpt}
                                    >
                                      <Icon name="file" />
                                      <span>
                                        {c.documentTitle} {c.locator ? `(${c.locator})` : ''}
                                      </span>
                                      {group.count > 1 && (
                                        <span className="citation-pill-count">×{group.count}</span>
                                      )}
                                    </Link>
                                  );
                                })}
                              </div>
                            </details>
                          )}
                        </div>
                      </div>
                    );
                  })}

                  {/* Optimistic Student Bubble while streaming */}
                  {showPendingUserBubble && pendingUserMessage && (
                    <div className="tutor-msg-wrapper student">
                      <div className="msg-header">
                        <strong>Bạn</strong>
                        <span className="msg-header-time">Đang gửi…</span>
                      </div>
                      <div className="msg-bubble">
                        <div className="msg-content-text">{pendingUserMessage.content}</div>
                      </div>
                    </div>
                  )}
                </>
              )}

              {/* Live Streaming Bubble */}
              {isStreaming && (
                <div className="tutor-msg-wrapper assistant streaming" role="status" aria-live="polite">
                  <div className="msg-header">
                    <span className="msg-avatar-badge" aria-hidden="true">
                      <Icon name="sparkles" />
                    </span>
                    <strong>Trợ lý Lumi</strong>
                    <span className="badge info animate-pulse">Đang giải đáp…</span>
                  </div>
                  <div className="msg-bubble">
                    {streamingContent ? (
                      <TutorMessageContent content={streamingContent} />
                    ) : (
                      <div className="tutor-streaming-placeholder">
                        <span className="tutor-typing-dots" aria-hidden="true">
                          <span />
                          <span />
                          <span />
                        </span>
                        <span>
                          {streamingStage === 'retrieving'
                            ? 'Đang tìm kiếm trong tài liệu lớp...'
                            : streamingStage === 'generating'
                              ? 'Lumi đang soạn câu trả lời...'
                              : streamingStage === 'locating'
                                ? 'Đang đối chiếu trích dẫn nguồn...'
                                : 'Đang tra cứu tài liệu và soạn hướng dẫn…'}
                        </span>
                      </div>
                    )}
                  </div>
                </div>
              )}
              </div>
            </div>

            {showScrollToBottom && (
              <button
                type="button"
                className="tutor-scroll-bottom-btn"
                aria-label="Cuộn xuống tin nhắn mới nhất"
                onClick={() => {
                  streamContainerRef.current?.scrollTo({
                    top: streamContainerRef.current.scrollHeight,
                    behavior: 'smooth',
                  });
                }}
              >
                <Icon name="chevronDown" />
                <span>Xuống cuối</span>
              </button>
            )}
          </div>

          {/* Unified Compact Composer */}
          <footer className="tutor-composer-area">
            <div className="tutor-composer-inner">
              {activeStepSession && activeConv && !explicitUnknownId && !isAssessmentLocked && (
                <div className="composer-step-bar" role="group" aria-label="Thao tác hướng dẫn từng bước">
                  <span className="composer-step-status">
                    Bước {lastAssistantMsg?.stepNumber ?? 1}
                    {lastAssistantMsg?.totalSteps ? `/${lastAssistantMsg.totalSteps}` : ''} · Trả lời bên dưới
                  </span>
                  <div className="composer-step-actions">
                    <button
                      type="button"
                      className="composer-step-chip"
                      onClick={() => void handleSendMessage(undefined, '', false, undefined, 'HINT')}
                      disabled={isStreaming}
                    >
                      Gợi ý thêm
                    </button>
                    {lastAssistantMsg?.allowSolutionReveal !== false && (
                      <button
                        type="button"
                        className="composer-step-chip"
                        onClick={() => void handleSendMessage(undefined, '', false, undefined, 'REVEAL')}
                        disabled={isStreaming || lastAssistantMsg?.canRevealSolution === false}
                        title={
                          lastAssistantMsg?.canRevealSolution === false && (lastAssistantMsg.attemptsUntilReveal ?? 0) > 0
                            ? `Cần thử trả lời hợp lệ thêm ${lastAssistantMsg.attemptsUntilReveal} lần nữa trước khi xem lời giải`
                            : 'Xem lời giải cho bước hiện tại'
                        }
                      >
                        {lastAssistantMsg?.canRevealSolution === false && (lastAssistantMsg.attemptsUntilReveal ?? 0) > 0
                          ? `Xem lời giải (cần thử thêm ${lastAssistantMsg.attemptsUntilReveal} lần)`
                          : 'Xem lời giải'}
                      </button>
                    )}
                    {mode === 'STEP_BY_STEP' && (
                      <button
                        type="button"
                        className="composer-step-chip"
                        onClick={() => void handleSendMessage(undefined, inputContent, false, undefined, 'ASK')}
                        disabled={isStreaming || !inputContent.trim()}
                        title="Bắt đầu câu hỏi mới thay vì kiểm tra bước hiện tại"
                      >
                        Hỏi câu mới
                      </button>
                    )}
                  </div>
                </div>
              )}

              <form onSubmit={handleSendMessage} className="composer-form">
                <div className="composer-box">
                  <label htmlFor="tutorMessageTextarea" className="sr-only">
                    Nội dung câu hỏi học tập
                  </label>
                  <textarea
                    ref={textareaRef}
                    id="tutorMessageTextarea"
                    className="composer-textarea"
                    placeholder={
                      explicitUnknownId
                        ? 'Cuộc trò chuyện không tồn tại hoặc bạn không có quyền truy cập.'
                        : isAssessmentLocked
                        ? 'Chức năng trợ lý tạm khóa trong thời gian diễn ra bài kiểm tra.'
                        : activeStepSession && mode === 'STEP_BY_STEP'
                        ? 'Nhập câu trả lời cho bước hiện tại để Lumi kiểm tra…'
                        : 'Đặt câu hỏi về bài học, công thức hoặc bài tập…'
                    }
                    rows={1}
                    value={inputContent}
                    onChange={e => handleInputChange(e.target.value)}
                    disabled={isAssessmentLocked || isStreaming || explicitUnknownId}
                    onKeyDown={e => {
                      if (e.key === 'Enter' && !e.shiftKey) {
                        e.preventDefault();
                        void handleSendMessage();
                      }
                    }}
                  />
                  <div className="composer-box-footer">
                    <span className="composer-hint-text">Enter để gửi · Shift+Enter xuống dòng</span>
                    <div className="composer-action-buttons">
                      {isStreaming ? (
                        <button
                          id="ux-stop-streaming-btn"
                          type="button"
                          className="button small danger tutor-stop-stream"
                          onClick={handleStopStreaming}
                          disabled={isStopping}
                        >
                          <Icon name="stop" />
                          <span>{isStopping ? 'Đang dừng…' : 'Dừng'}</span>
                        </button>
                      ) : (
                        <button
                          id="ux-send-message-btn"
                          type="submit"
                          className="button small primary tutor-action-primary tutor-send-btn"
                          disabled={isAssessmentLocked || !inputContent.trim() || explicitUnknownId}
                        >
                          <Icon name="send" />
                          <span>{activeStepSession && mode === 'STEP_BY_STEP' ? 'Kiểm tra' : 'Gửi'}</span>
                        </button>
                      )}
                    </div>
                  </div>
                </div>
              </form>
            </div>
          </footer>
        </section>

        {/* Right Column: Split Document Preview OR Citations / Docs / Notes */}
        {isDesktopSplitPreview && previewTarget ? (
          <aside className="tutor-preview-col card">
            <TutorDocumentPreviewPane
              target={previewTarget}
              previewCache={previewCacheRef.current}
              pdfUrlCache={pdfUrlCacheRef.current}
              isWide={isPreviewWide}
              onToggleWide={() => setIsPreviewWide(v => !v)}
              onSelectSibling={group =>
                openCitationPreview(group, previewTarget.siblings ?? activeGroupedCitations)
              }
              onAskAboutPage={handleAskFromPreview}
              onBackToList={() => {
                setPreviewTarget(null);
                setShowCitationsDesktop(true);
              }}
              onClose={() => setPreviewTarget(null)}
            />
          </aside>
        ) : (
          <aside className="tutor-citations-col card">
            <div className="citations-section-header">
              <div className="citations-header-title">
                <Icon name="book" />
                <h3>Tài liệu & Căn cứ</h3>
              </div>
              {activeClassId && (
                <Link className="tutor-documents-inline-link" href={`/student/classes/${activeClassId}/documents`}>
                  <Icon name="folder" />
                  <span>Mở thư viện</span>
                </Link>
              )}
            </div>

            <div className="tutor-right-tabs" role="tablist" aria-label="Bảng thông tin bên phải">
              <button
                type="button"
                role="tab"
                aria-selected={rightPanelTab === 'citations'}
                className={`tutor-right-tab ${rightPanelTab === 'citations' ? 'active' : ''}`}
                onClick={() => setRightPanelTab('citations')}
              >
                Căn cứ ({activeGroupedCitations.length})
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={rightPanelTab === 'documents'}
                className={`tutor-right-tab ${rightPanelTab === 'documents' ? 'active' : ''}`}
                onClick={() => setRightPanelTab('documents')}
              >
                Tài liệu ({classDocuments.length})
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={rightPanelTab === 'notes'}
                className={`tutor-right-tab ${rightPanelTab === 'notes' ? 'active' : ''}`}
                onClick={() => setRightPanelTab('notes')}
              >
                Ghi chú ({tutorData.quickNotes.length})
              </button>
            </div>

            <div className="tutor-right-tab-body">
              {rightPanelTab === 'citations' && (
                <div className="citations-list">
                  {isLoadingSelectedConv ? (
                    <p className="citations-empty-note">Đang tải căn cứ tài liệu…</p>
                  ) : activeGroupedCitations.length === 0 ? (
                    <p className="citations-empty-note">
                      Chưa có trích dẫn tài liệu cụ thể trong đoạn hội thoại này. Bạn có thể chuyển sang tab Tài liệu để mở tài liệu đọc song song.
                    </p>
                  ) : (
                    activeGroupedCitations.map(group => {
                      const cite = group.primary;
                      const previewable = isPreviewableCitation(cite);
                      const tabHref = buildCitationReaderHref(cite.readerHref, {
                        pageNumber: cite.pageNumber,
                        quote: isFigureReading(cite) ? undefined : (group.quotes[0] ?? cite.excerpt),
                        version: cite.version,
                      });
                      return (
                        <div key={group.key} className="citation-card card">
                          <div className="citation-card-top">
                            <span className={`badge ${cite.isAccessible ? 'primary' : 'secondary'}`}>
                              {!cite.isAccessible
                                ? 'Trích dẫn cũ'
                                : isFigureReading(cite)
                                  ? 'Đọc từ hình'
                                  : group.count > 1
                                    ? `Trích dẫn ×${group.count}`
                                    : 'Trích dẫn'}
                            </span>
                            <span className="citation-locator-label">{cite.locator}</span>
                          </div>
                          <strong className="citation-doc-name">{cite.documentTitle}</strong>
                          {cite.isAccessible ? (
                            <>
                              <CitationExcerpt cite={cite} quote={group.quotes[0]} />
                              <div className="citation-card-actions">
                                {previewable ? (
                                  <button
                                    type="button"
                                    className="link-button tutor-open-preview-btn"
                                    onClick={() => openCitationPreview(group, activeGroupedCitations)}
                                  >
                                    <Icon name="book" />
                                    <span>Xem bên cạnh</span>
                                  </button>
                                ) : (
                                  <Link href={cite.readerHref} className="link-button">
                                    Mở danh sách tài liệu →
                                  </Link>
                                )}
                                {previewable && tabHref !== '#' && (
                                  <a
                                    href={tabHref}
                                    target="_blank"
                                    rel="noopener noreferrer"
                                    className="tutor-card-external-link"
                                    aria-label={`Mở ${cite.documentTitle} ở tab mới`}
                                    title="Mở toàn trang ở tab mới"
                                  >
                                    <Icon name="external" />
                                  </a>
                                )}
                              </div>
                            </>
                          ) : (
                            <p className="citation-revoked-note">
                              Tài liệu gốc đã bị thu hồi hoặc bạn không còn quyền truy cập.
                            </p>
                          )}
                        </div>
                      );
                    })
                  )}
                </div>
              )}

              {rightPanelTab === 'documents' && (
                <div className="tutor-class-docs-list">
                  {classDocuments.length === 0 ? (
                    <p className="citations-empty-note">Lớp học chưa có tài liệu nào được chia sẻ.</p>
                  ) : (
                    classDocuments.map(doc => (
                      <button
                        key={doc.id}
                        type="button"
                        className="tutor-class-doc-card card"
                        onClick={() => openDocumentPreview(doc)}
                      >
                        <div className="tutor-class-doc-top">
                          <span className="badge primary">{doc.format}</span>
                          {doc.locatorCountLabel && (
                            <span className="citation-locator-label">{doc.locatorCountLabel}</span>
                          )}
                        </div>
                        <strong className="citation-doc-name">{doc.title}</strong>
                        <span className="tutor-class-doc-cta">Mở đọc song song →</span>
                      </button>
                    ))
                  )}
                </div>
              )}

              {rightPanelTab === 'notes' && (
                <div className="quick-notes-list">
                  {tutorData.quickNotes.length === 0 ? (
                    <p className="quick-notes-empty-note">Chưa có ghi chú nào trong lớp này.</p>
                  ) : (
                    tutorData.quickNotes.map(n => (
                      <div key={n.id} className="quick-note-item card">
                        <div className="quick-note-meta">
                          <span className="badge info">{n.locator}</span>
                          <span className="quick-note-doc">{n.documentTitle}</span>
                        </div>
                        <p className="quick-note-text line-clamp-3">{n.noteText}</p>
                      </div>
                    ))
                  )}
                </div>
              )}
            </div>
          </aside>
        )}
      </div>

      {/* Compact-Viewport Document Preview Dialog */}
      {previewTarget && isCompactViewport && (
        <Dialog
          open
          title={previewTarget.documentTitle}
          className="tutor-preview-dialog"
          onClose={() => setPreviewTarget(null)}
        >
          <TutorDocumentPreviewPane
            target={previewTarget}
            previewCache={previewCacheRef.current}
            pdfUrlCache={pdfUrlCacheRef.current}
            isWide={false}
            isCompact
            onToggleWide={() => {}}
            onSelectSibling={group =>
              openCitationPreview(group, previewTarget.siblings ?? activeGroupedCitations)
            }
            onAskAboutPage={handleAskFromPreview}
            onClose={() => setPreviewTarget(null)}
          />
        </Dialog>
      )}

      {/* Mobile Drawer: Conversation History */}
      <Dialog open={isDrawerHistoryOpen} title="Lịch sử hỏi đáp" onClose={() => setIsDrawerHistoryOpen(false)}>
        <div className="mobile-history-list">
          <button
            type="button"
            className="button primary tutor-new-dialog-btn"
            disabled={isAssessmentLocked || isStreaming}
            onClick={() => {
              handleOpenNewCompose();
              setIsDrawerHistoryOpen(false);
            }}
          >
            <Icon name="plus" />
            Cuộc trò chuyện mới
          </button>
          {conversations.map(conv => {
            const previewText = collapseWhitespace(conv.preview);
            const canRename = Boolean(adapter.tutor.renameConversation);
            const canDelete = Boolean(adapter.tutor.deleteConversation);
            const isEditing = editingConvId === conv.id;
            return (
              <div
                key={conv.id}
                className={`history-conv-row ${selectedConvId === conv.id ? 'active' : ''}`}
              >
                {isEditing ? (
                  <div className={`history-conv-item history-conv-editing ${selectedConvId === conv.id ? 'active' : ''}`}>
                    <input
                      type="text"
                      className="history-conv-rename-input"
                      value={editingTitle}
                      maxLength={200}
                      autoFocus
                      aria-label="Tên cuộc trò chuyện mới"
                      onFocus={event => event.currentTarget.select()}
                      onChange={event => setEditingTitle(event.target.value)}
                      onBlur={() => void handleCommitRenameConv(conv)}
                      onKeyDown={event => {
                        if (event.key === 'Enter') {
                          event.preventDefault();
                          event.currentTarget.blur();
                        } else if (event.key === 'Escape') {
                          event.preventDefault();
                          handleCancelRenameConv();
                        }
                      }}
                    />
                    {previewText && <span className="conv-preview">{previewText}</span>}
                    <span className="conv-timestamp">{formatDateTimeVi(conv.updatedAt)}</span>
                  </div>
                ) : (
                  <button
                    type="button"
                    aria-current={selectedConvId === conv.id ? 'true' : undefined}
                    className={`history-conv-item ${selectedConvId === conv.id ? 'active' : ''}`}
                    onClick={() => {
                      handleSelectConv(conv.id);
                      setIsDrawerHistoryOpen(false);
                    }}
                  >
                    <span className="conv-title" title={conv.title}>
                      {conv.title}
                    </span>
                    {previewText && <span className="conv-preview">{previewText}</span>}
                    <span className="conv-timestamp">{formatDateTimeVi(conv.updatedAt)}</span>
                  </button>
                )}
                {!isEditing && (canRename || canDelete) && (
                  <div className="history-conv-actions">
                    {canRename && (
                      <button
                        type="button"
                        className="history-conv-action-btn"
                        aria-label={`Đổi tên cuộc trò chuyện ${conv.title}`}
                        title="Đổi tên cuộc trò chuyện"
                        disabled={renamingConvId === conv.id || deletingConvId === conv.id}
                        onClick={() => handleStartRenameConv(conv)}
                      >
                        <Icon name="edit" />
                      </button>
                    )}
                    {canDelete && (
                      <button
                        type="button"
                        className="history-conv-action-btn history-conv-delete-btn"
                        aria-label={`Xóa cuộc trò chuyện ${conv.title}`}
                        title="Xóa cuộc trò chuyện"
                        disabled={deletingConvId === conv.id}
                        onClick={() => setDeleteCandidate(conv)}
                      >
                        <Icon name="trash" />
                      </button>
                    )}
                  </div>
                )}
              </div>
            );
          })}
          <p className="tutor-privacy-note">Hội thoại riêng tư mặc định</p>
        </div>
      </Dialog>

      {/* Confirm Delete Conversation Dialog */}
      <Dialog
        open={deleteCandidate !== null}
        title="Xóa cuộc trò chuyện?"
        onClose={() => {
          if (!deletingConvId) setDeleteCandidate(null);
        }}
      >
        <div className="tutor-delete-dialog-body">
          <p>
            Bạn có chắc muốn xóa cuộc trò chuyện{' '}
            <strong>{deleteCandidate?.title}</strong>? Toàn bộ tin nhắn trong hội thoại này sẽ bị xóa vĩnh viễn.
          </p>
          <div className="tutor-delete-dialog-actions">
            <button
              type="button"
              className="button secondary"
              disabled={deletingConvId !== null}
              onClick={() => setDeleteCandidate(null)}
            >
              Hủy
            </button>
            <button
              type="button"
              className="button danger"
              disabled={deletingConvId !== null}
              onClick={() => void handleConfirmDeleteConv()}
            >
              {deletingConvId ? 'Đang xóa...' : 'Xóa hội thoại'}
            </button>
          </div>
        </div>
      </Dialog>

      {/* Mobile Drawer: Citations & Notes */}
      <Dialog open={isDrawerCitationsOpen} title="Căn cứ & Tài liệu" onClose={() => setIsDrawerCitationsOpen(false)}>
        <div className="mobile-citations-list">
          {activeClassId && (
            <Link className="button tutor-documents-link" href={`/student/classes/${activeClassId}/documents`}>
              <Icon name="folder" />
              Xem tài liệu lớp
            </Link>
          )}
          {activeGroupedCitations.length === 0 && (
            <p className="citations-empty-note">Chưa có trích dẫn trong câu trả lời này.</p>
          )}
          {activeGroupedCitations.map(group => {
            const cite = group.primary;
            const previewable = isPreviewableCitation(cite);
            const tabHref = buildCitationReaderHref(cite.readerHref, {
              pageNumber: cite.pageNumber,
              quote: isFigureReading(cite) ? undefined : (group.quotes[0] ?? cite.excerpt),
              version: cite.version,
            });
            return (
              <div key={group.key} className="citation-card card">
                <strong className="citation-doc-name">
                  {cite.documentTitle} {cite.locator ? `(${cite.locator})` : ''}
                </strong>
                {cite.isAccessible ? (
                  <>
                    <CitationExcerpt cite={cite} quote={group.quotes[0]} />
                    <div className="citation-card-actions">
                      {previewable ? (
                        <button
                          type="button"
                          className="link-button tutor-open-preview-btn"
                          onClick={() => openCitationPreview(group, activeGroupedCitations)}
                        >
                          <Icon name="book" />
                          <span>Xem tài liệu</span>
                        </button>
                      ) : (
                        <Link href={cite.readerHref} className="link-button">
                          Mở tài liệu đúng vị trí
                        </Link>
                      )}
                      {previewable && tabHref !== '#' && (
                        <a
                          href={tabHref}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="tutor-card-external-link"
                          aria-label={`Mở ${cite.documentTitle} ở tab mới`}
                        >
                          <Icon name="external" />
                        </a>
                      )}
                    </div>
                  </>
                ) : (
                  <p className="citation-revoked-note">Tài liệu không còn khả dụng.</p>
                )}
              </div>
            );
          })}
          {classDocuments.length > 0 && (
            <section className="mobile-quick-notes">
              <h3>Tài liệu trong lớp</h3>
              {classDocuments.map(doc => (
                <button
                  key={doc.id}
                  type="button"
                  className="tutor-class-doc-card card"
                  onClick={() => openDocumentPreview(doc)}
                >
                  <strong className="citation-doc-name">{doc.title}</strong>
                  <span className="tutor-class-doc-cta">Mở xem tài liệu →</span>
                </button>
              ))}
            </section>
          )}
          <section className="mobile-quick-notes">
            <h3>Ghi chú bài học</h3>
            {tutorData.quickNotes.length === 0 ? (
              <p className="quick-notes-empty-note">Chưa có ghi chú nào trong lớp này.</p>
            ) : (
              tutorData.quickNotes.map(note => (
                <article className="quick-note-item card" key={note.id}>
                  <span className="note-locator-badge">{note.locator}</span>
                  <p className="quick-note-text">{note.noteText}</p>
                </article>
              ))
            )}
          </section>
        </div>
      </Dialog>
    </div>
  );
}
