'use client';

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { adapter } from '@/lib/data';
import { errorMessage } from '@/lib/api/errors';
import type { NotificationItem } from '@/lib/domain';
import { useSession } from './session-provider';

const POLL_INTERVAL_MS = 30_000;
const VISIBILITY_THROTTLE_MS = 10_000;
const RECENT_LIMIT = 8;

export type NotificationBadgeContextValue = {
  unreadCount: number;
  recentItems: readonly Readonly<NotificationItem>[];
  loading: boolean;
  busy: boolean;
  error: string | null;
  refresh(): Promise<void>;
  markOneRead(id: string): Promise<boolean>;
  markAllRead(): Promise<boolean>;
  syncSummary(unreadCount: number, items?: readonly Readonly<NotificationItem>[]): void;
};

const fallbackValue: NotificationBadgeContextValue = {
  unreadCount: 0,
  recentItems: [],
  loading: false,
  busy: false,
  error: null,
  async refresh() {},
  async markOneRead() {
    return false;
  },
  async markAllRead() {
    return false;
  },
  syncSummary() {},
};

const NotificationBadgeContext = createContext<NotificationBadgeContextValue>(fallbackValue);

export function NotificationBadgeProvider({ children }: { children: ReactNode }) {
  const session = useSession();
  const actorId = session.status === 'authenticated' && session.user ? session.user.id : null;
  const [unreadCount, setUnreadCount] = useState(0);
  const [recentItems, setRecentItems] = useState<readonly Readonly<NotificationItem>[]>([]);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const generationRef = useRef(0);
  const lastFetchedAtRef = useRef(0);
  const inFlightRef = useRef<Promise<void> | null>(null);

  const loadSummary = useCallback(
    async (force = false) => {
      if (!actorId) return;
      if (!force && inFlightRef.current) return inFlightRef.current;
      const expectedGen = generationRef.current;
      let run: Promise<void> | undefined;
      run = (async () => {
        setLoading(prev => (lastFetchedAtRef.current === 0 ? true : prev));
        setError(null);
        try {
          const page = await adapter.notifications.listPage({ limit: RECENT_LIMIT });
          if (generationRef.current !== expectedGen) return;
          lastFetchedAtRef.current = Date.now();
          setUnreadCount(page.unreadCount);
          setRecentItems(page.items.slice(0, RECENT_LIMIT));
        } catch (err) {
          if (generationRef.current !== expectedGen) return;
          setError(errorMessage(err));
        } finally {
          if (generationRef.current === expectedGen) {
            setLoading(false);
            if (inFlightRef.current === run) inFlightRef.current = null;
          }
        }
      })();
      inFlightRef.current = run;
      return run;
    },
    [actorId],
  );

  useEffect(() => {
    const gen = ++generationRef.current;
    lastFetchedAtRef.current = 0;
    inFlightRef.current = null;
    if (!actorId) {
      setUnreadCount(0);
      setRecentItems([]);
      setLoading(false);
      setBusy(false);
      setError(null);
      return;
    }

    void loadSummary(true);

    const intervalId = window.setInterval(() => {
      if (generationRef.current !== gen) return;
      if (typeof document === 'undefined' || document.visibilityState === 'visible') {
        void loadSummary(false);
      }
    }, POLL_INTERVAL_MS);

    const onVisibilityChange = () => {
      if (generationRef.current !== gen) return;
      if (
        document.visibilityState === 'visible' &&
        Date.now() - lastFetchedAtRef.current >= VISIBILITY_THROTTLE_MS
      ) {
        void loadSummary(false);
      }
    };

    document.addEventListener('visibilitychange', onVisibilityChange);
    return () => {
      generationRef.current++;
      window.clearInterval(intervalId);
      document.removeEventListener('visibilitychange', onVisibilityChange);
    };
  }, [actorId, loadSummary]);

  const markOneRead = useCallback(
    async (id: string): Promise<boolean> => {
      if (!actorId) return false;
      const expectedGen = generationRef.current;
      setBusy(true);
      setError(null);
      try {
        await adapter.notifications.markAsRead(id);
        if (generationRef.current !== expectedGen) return false;
        let decremented = false;
        setRecentItems(prev =>
          prev.map(item => {
            if (item.id !== id) return item;
            if (!item.isRead) decremented = true;
            return { ...item, isRead: true };
          }),
        );
        if (decremented) {
          setUnreadCount(prev => Math.max(0, prev - 1));
        }
        return true;
      } catch (err) {
        if (generationRef.current === expectedGen) setError(errorMessage(err));
        return false;
      } finally {
        if (generationRef.current === expectedGen) setBusy(false);
      }
    },
    [actorId],
  );

  const markAllRead = useCallback(async (): Promise<boolean> => {
    if (!actorId) return false;
    const expectedGen = generationRef.current;
    setBusy(true);
    setError(null);
    try {
      await adapter.notifications.markAllAsRead();
      if (generationRef.current !== expectedGen) return false;
      setUnreadCount(0);
      setRecentItems(prev => prev.map(item => (item.isRead ? item : { ...item, isRead: true })));
      return true;
    } catch (err) {
      if (generationRef.current === expectedGen) setError(errorMessage(err));
      return false;
    } finally {
      if (generationRef.current === expectedGen) setBusy(false);
    }
  }, [actorId]);

  const syncSummary = useCallback(
    (nextUnreadCount: number, items?: readonly Readonly<NotificationItem>[]) => {
      if (!actorId) return;
      setUnreadCount(Math.max(0, nextUnreadCount));
      if (items) {
        setRecentItems(items.slice(0, RECENT_LIMIT));
        lastFetchedAtRef.current = Date.now();
      }
    },
    [actorId],
  );

  const value = useMemo<NotificationBadgeContextValue>(
    () => ({
      unreadCount,
      recentItems,
      loading,
      busy,
      error,
      refresh: () => loadSummary(true),
      markOneRead,
      markAllRead,
      syncSummary,
    }),
    [unreadCount, recentItems, loading, busy, error, loadSummary, markOneRead, markAllRead, syncSummary],
  );

  return <NotificationBadgeContext.Provider value={value}>{children}</NotificationBadgeContext.Provider>;
}

export function useNotificationBadge(): NotificationBadgeContextValue {
  return useContext(NotificationBadgeContext);
}
