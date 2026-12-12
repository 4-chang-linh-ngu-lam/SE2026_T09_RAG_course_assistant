'use client';

import { useEffect, useMemo, useRef, useState } from 'react';
import { adapter } from '@/lib/data';
import type { NotificationItem, User, WorkspaceData } from '@/lib/domain';
import { ApiError } from '@/lib/api/errors';
import { matchRoute, canOpenRoute } from '@/lib/navigation';
import { useNotificationBadge } from '@/components/notification-provider';
import { useGuardedRouter as useRouter } from '@/components/unsaved-changes';
import {
  createNotificationReadController,
  type NotificationReadController,
  type NotificationReadState,
  type NotificationSnapshotRequest,
} from '@/lib/notification-read-controller';

export type CategoryFilter = 'ALL' | NotificationItem['category'];
export type ClassOption = { readonly id: string; readonly name: string };

const emptyState = (actorId: string): NotificationReadState => ({
  actorId,
  items: [],
  unreadCount: 0,
  busy: false,
  reconciling: false,
  issue: null,
  snapshotError: null,
});

function mergeUniqueItems(
  primary: readonly NotificationItem[],
  secondary: readonly NotificationItem[],
): NotificationItem[] {
  const seen = new Set<string>();
  const result: NotificationItem[] = [];
  for (const item of primary) {
    if (seen.has(item.id)) continue;
    seen.add(item.id);
    result.push({ ...item });
  }
  for (const item of secondary) {
    if (seen.has(item.id)) continue;
    seen.add(item.id);
    result.push({ ...item });
  }
  return result;
}

/** Business controller for NotificationCenter UI, filtering, pagination, and global badge sync. */
export function useNotificationState(data: WorkspaceData | null, user: User, reloadParent: () => void) {
  const router = useRouter();
  const badge = useNotificationBadge();
  const actorId = user.id;

  const [state, setState] = useState<NotificationReadState>(() => emptyState(actorId));
  const [filter, setFilter] = useState<'all' | 'unread'>('all');
  const [categoryFilter, setCategoryFilter] = useState<CategoryFilter>('ALL');
  const [classFilter, setClassFilter] = useState<string>('ALL');
  const [searchQuery, setSearchQuery] = useState('');
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [accessNotice, setAccessNotice] = useState<string | null>(null);
  const [sessionReadIds, setSessionReadIds] = useState<string[]>([]);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);

  const controllerRef = useRef<NotificationReadController | null>(null);
  const extraItemsRef = useRef<NotificationItem[]>([]);
  const snapshotRef = useRef(data);
  snapshotRef.current = data;
  const generation = useRef(0);
  const syncSummaryRef = useRef(badge.syncSummary);
  syncSummaryRef.current = badge.syncSummary;

  useEffect(() => {
    const expected = ++generation.current;
    extraItemsRef.current = [];
    let controller: NotificationReadController;

    const receive = async (ticket: NotificationSnapshotRequest) => {
      try {
        const response = await adapter.workspace.load('account.notifications', {});
        if (generation.current !== expected) return;
        if (response.kind === 'unavailable') throw new ApiError('UNAVAILABLE', response.message, 503);
        const fresh = response.kind === 'ready' ? response.notifications ?? [] : [];
        const merged = extraItemsRef.current.length > 0 ? mergeUniqueItems(fresh, extraItemsRef.current) : fresh;
        if (response.kind === 'ready' && extraItemsRef.current.length === 0) {
          setNextCursor(response.notificationNextCursor ?? null);
        }
        controller.receiveSnapshot(
          merged,
          ticket,
          response.kind === 'ready' ? response.notificationUnreadCount : undefined,
        );
      } catch (error) {
        if (generation.current === expected) controller.rejectSnapshot(error, ticket);
      }
    };

    controller = createNotificationReadController({
      actorId,
      markOne: id => adapter.notifications.markAsRead(id),
      markAll: () => adapter.notifications.markAllAsRead(),
      reload: receive,
    });
    controllerRef.current = controller;

    const unsubscribe = controller.subscribe(() => {
      if (generation.current === expected) setState(controller.getState());
    });

    const snapshot = snapshotRef.current;
    controller.receiveSnapshot(
      snapshot?.kind === 'ready' ? snapshot.notifications ?? [] : [],
      undefined,
      snapshot?.kind === 'ready' ? snapshot.notificationUnreadCount : undefined,
    );
    setNextCursor(snapshot?.kind === 'ready' ? snapshot.notificationNextCursor ?? null : null);
    setState(controller.getState());
    setFilter('all');
    setCategoryFilter('ALL');
    setClassFilter('ALL');
    setSearchQuery('');
    setSelectedId(null);
    setAccessNotice(null);
    setSessionReadIds([]);
    setLoadingMore(false);

    return () => {
      ++generation.current;
      unsubscribe();
      controller.dispose();
      if (controllerRef.current === controller) controllerRef.current = null;
    };
  }, [actorId]);

  useEffect(() => {
    extraItemsRef.current = [];
    setSessionReadIds([]);
    if (data?.kind === 'ready') {
      setNextCursor(data.notificationNextCursor ?? null);
      controllerRef.current?.receiveSnapshot(data.notifications ?? [], undefined, data.notificationUnreadCount);
    } else if (data?.kind === 'empty') {
      setNextCursor(null);
      controllerRef.current?.receiveSnapshot([]);
    }
  }, [data, actorId]);

  // Honor ?selected=<id> when arriving from Topbar bell popover.
  useEffect(() => {
    if (typeof window === 'undefined' || state.items.length === 0) return;
    try {
      const target = new URLSearchParams(window.location.search).get('selected');
      if (target && state.items.some(item => item.id === target)) {
        setSelectedId(target);
      }
    } catch {
      // Ignore malformed query strings.
    }
  }, [state.items]);

  const currentState = state.actorId === actorId ? state : emptyState(actorId);

  // Sync confirmed unread count and top items back to the global Topbar/Sidebar badge.
  useEffect(() => {
    if (data?.kind !== 'ready' || state.actorId !== actorId) return;
    syncSummaryRef.current(currentState.unreadCount, currentState.items);
  }, [data?.kind, actorId, state.actorId, currentState.unreadCount, currentState.items]);

  const sessionReadSet = useMemo(() => new Set(sessionReadIds), [sessionReadIds]);

  // Fix UX bug: when on "Chưa đọc" tab, keep items read during the current tab session visible until tab switch or refresh.
  const tabItems = useMemo(() => {
    if (filter === 'all') return currentState.items;
    return currentState.items.filter(item => !item.isRead || sessionReadSet.has(item.id));
  }, [currentState.items, filter, sessionReadSet]);

  const categoryCounts = useMemo(() => {
    const counts: Record<CategoryFilter, number> = {
      ALL: tabItems.length,
      ASSIGNMENT: 0,
      EXAM: 0,
      MATERIAL: 0,
      CLASS: 0,
      SYSTEM: 0,
    };
    for (const item of tabItems) {
      counts[item.category] = (counts[item.category] ?? 0) + 1;
    }
    return counts;
  }, [tabItems]);

  const classOptions = useMemo<readonly ClassOption[]>(() => {
    const map = new Map<string, string>();
    for (const item of currentState.items) {
      if (item.classId && item.className && !map.has(item.classId)) {
        map.set(item.classId, item.className);
      }
    }
    return Array.from(map.entries())
      .map(([id, name]) => ({ id, name }))
      .sort((a, b) => a.name.localeCompare(b.name, 'vi'));
  }, [currentState.items]);

  const items = useMemo(() => {
    const normalizedSearch = searchQuery.trim().toLocaleLowerCase('vi');
    return tabItems.filter(item => {
      if (categoryFilter !== 'ALL' && item.category !== categoryFilter) return false;
      if (classFilter !== 'ALL' && item.classId !== classFilter) return false;
      if (normalizedSearch) {
        const haystack = [item.title, item.content, item.className, item.categoryLabel]
          .filter(Boolean)
          .join(' ')
          .toLocaleLowerCase('vi');
        if (!haystack.includes(normalizedSearch)) return false;
      }
      return true;
    });
  }, [tabItems, categoryFilter, classFilter, searchQuery]);

  const selected = items.find(item => item.id === selectedId) ?? items[0] ?? null;
  const hasActiveFilters = categoryFilter !== 'ALL' || classFilter !== 'ALL' || searchQuery.trim().length > 0;

  function markItemRead(id: string) {
    if (filter === 'unread') {
      setSessionReadIds(prev => (prev.includes(id) ? prev : [...prev, id]));
    }
    void controllerRef.current?.markOne(id);
  }

  function select(id: string) {
    const item = currentState.items.find(row => row.id === id);
    if (!item) return;
    setSelectedId(id);
    setAccessNotice(null);
    if (!item.isRead) markItemRead(id);
  }

  function markOnly(id: string) {
    const item = currentState.items.find(row => row.id === id);
    if (!item || item.isRead) return;
    setAccessNotice(null);
    markItemRead(id);
  }

  function handleFilter(nextFilter: 'all' | 'unread') {
    setSessionReadIds([]);
    setFilter(nextFilter);
  }

  function clearFilters() {
    setCategoryFilter('ALL');
    setClassFilter('ALL');
    setSearchQuery('');
  }

  function navigate(item: Readonly<NotificationItem>, hrefOverride?: string) {
    const targetHref = hrefOverride ?? item.targetHref;
    if (!targetHref || !currentState.items.some(row => row.id === item.id)) return;
    const route = matchRoute(targetHref);
    if (!route) {
      setAccessNotice('Đường dẫn không tồn tại trên hệ thống.');
      return;
    }
    if (!canOpenRoute(route, user.roles)) {
      setAccessNotice('Bạn không có quyền truy cập vào nội dung này.');
      return;
    }
    setAccessNotice(null);
    router.push(targetHref);
  }

  async function loadMore() {
    if (!nextCursor || loadingMore || currentState.busy || currentState.reconciling) return;
    const expected = generation.current;
    setLoadingMore(true);
    try {
      const page = await adapter.notifications.listPage({ limit: 50, cursor: nextCursor });
      if (generation.current !== expected) return;
      extraItemsRef.current = mergeUniqueItems(extraItemsRef.current, page.items);
      const merged = mergeUniqueItems(controllerRef.current?.getState().items ?? [], page.items);
      setNextCursor(page.nextCursor);
      controllerRef.current?.receiveSnapshot(merged, undefined, page.unreadCount);
    } catch {
      // Keep existing items intact on transient load-more failure.
    } finally {
      if (generation.current === expected) setLoadingMore(false);
    }
  }

  return {
    loadState: !data ? ('loading' as const) : data.kind === 'unavailable' ? ('unavailable' as const) : ('ready' as const),
    loadMessage: data?.kind === 'unavailable' || data?.kind === 'empty' ? data.message : undefined,
    items,
    selected,
    filter,
    categoryFilter,
    classFilter,
    searchQuery,
    categoryCounts,
    classOptions,
    hasActiveFilters,
    totalCount: currentState.items.length,
    unreadCount: currentState.unreadCount,
    hasMore: Boolean(nextCursor),
    loadingMore,
    busy: currentState.busy || currentState.reconciling,
    issue: currentState.issue,
    snapshotError: currentState.snapshotError,
    accessNotice,
    sessionReadIds: sessionReadSet,
    onSelect: select,
    onMarkOnly: markOnly,
    onFilter: handleFilter,
    onCategoryFilter: setCategoryFilter,
    onClassFilter: setClassFilter,
    onSearchQuery: setSearchQuery,
    onClearFilters: clearFilters,
    onLoadMore: () => {
      void loadMore();
    },
    onNavigate: navigate,
    onMarkAll: () => {
      setSessionReadIds([]);
      void controllerRef.current?.markAll();
    },
    onRetry: () => {
      void controllerRef.current?.retry();
    },
    onReconcile: () => {
      controllerRef.current?.reconcile();
    },
    onRefresh: () => {
      extraItemsRef.current = [];
      setSessionReadIds([]);
      if (!data || data.kind !== 'ready') reloadParent();
      else controllerRef.current?.refresh();
    },
  };
}
