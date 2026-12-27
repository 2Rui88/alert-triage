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
import * as api from '../api/endpoints';
import { isAbortError, isApiError } from '../api/http';
import type { NotificationView } from '../api/types';
import { useAuth } from '../auth/AuthContext';
import { describeError } from '../lib/errors';
import { PERMISSIONS, hasPermission } from '../lib/permissions';

export const NOTIFICATIONS_POLL_MS = 45_000;
export const NOTIFICATIONS_PAGE_LIMIT = 50;

export interface NotificationsContextValue {
  items: NotificationView[];
  unreadCount: number;
  loading: boolean;
  refreshing: boolean;
  error: unknown;
  lastUpdatedAt: number | null;
  markingIds: ReadonlySet<string>;
  markingAll: boolean;
  actionError: string | null;
  canMarkRead: boolean;
  available: boolean;
  refresh: (options?: { silent?: boolean }) => Promise<void>;
  markRead: (id: string) => Promise<void>;
  markAllRead: () => Promise<void>;
  clearActionError: () => void;
}

const NotificationsContext = createContext<NotificationsContextValue | null>(null);

function isNotification(value: unknown): value is NotificationView {
  return (
    typeof value === 'object' &&
    value !== null &&
    typeof (value as { id?: unknown }).id === 'string'
  );
}

export function NotificationsProvider({ children }: { children: ReactNode }) {
  const { user } = useAuth();
  const available = hasPermission(user, PERMISSIONS.notificationsRead);
  const canMarkRead = hasPermission(user, PERMISSIONS.notificationsMarkRead);

  const [items, setItems] = useState<NotificationView[]>([]);
  const [unreadCount, setUnreadCount] = useState(0);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [lastUpdatedAt, setLastUpdatedAt] = useState<number | null>(null);
  const [markingIds, setMarkingIds] = useState<ReadonlySet<string>>(new Set());
  const [markingAll, setMarkingAll] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);

  const mountedRef = useRef(true);
  const availableRef = useRef(available);
  availableRef.current = available;
  const canMarkReadRef = useRef(canMarkRead);
  canMarkReadRef.current = canMarkRead;
  const itemsRef = useRef(items);
  itemsRef.current = items;
  const inFlightRef = useRef<Promise<void> | null>(null);
  const markingRef = useRef<Set<string>>(new Set());
  const markingAllRef = useRef(false);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const refresh = useCallback(async (options?: { silent?: boolean }): Promise<void> => {
    if (!availableRef.current) return;
    if (inFlightRef.current) return inFlightRef.current;

    const run = (async () => {
      if (!options?.silent) setRefreshing(true);
      try {
        const response = await api.listNotifications({ limit: NOTIFICATIONS_PAGE_LIMIT });
        if (!mountedRef.current) return;
        const nextItems = Array.isArray(response.items) ? response.items.filter(isNotification) : [];
        const nextUnread =
          typeof response.unread_count === 'number' && Number.isFinite(response.unread_count)
            ? Math.max(0, response.unread_count)
            : nextItems.filter((item) => !item.read_at).length;
        setItems(nextItems);
        setUnreadCount(nextUnread);
        setError(null);
        setLastUpdatedAt(Date.now());
      } catch (loadError) {
        if (!mountedRef.current || isAbortError(loadError)) return;
        setError(loadError);
      } finally {
        if (mountedRef.current) {
          setLoading(false);
          setRefreshing(false);
        }
      }
    })();

    inFlightRef.current = run;
    try {
      await run;
    } finally {
      if (inFlightRef.current === run) inFlightRef.current = null;
    }
  }, []);

  useEffect(() => {
    if (!available) {
      setLoading(false);
      return;
    }
    void refresh();
    const timer = window.setInterval(() => {
      if (document.visibilityState !== 'hidden') {
        void refresh({ silent: true });
      }
    }, NOTIFICATIONS_POLL_MS);
    const onVisibilityChange = () => {
      if (document.visibilityState === 'visible') {
        void refresh({ silent: true });
      }
    };
    document.addEventListener('visibilitychange', onVisibilityChange);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', onVisibilityChange);
    };
  }, [available, refresh]);

  const markRead = useCallback(async (id: string): Promise<void> => {
    if (!canMarkReadRef.current || id === '') return;
    const target = itemsRef.current.find((item) => item.id === id);
    if (!target || target.read_at) return;
    if (markingRef.current.has(id)) return;
    markingRef.current.add(id);
    setMarkingIds(new Set(markingRef.current));
    setActionError(null);
    try {
      await api.markNotificationRead(id);
      if (!mountedRef.current) return;
      const readAt = new Date().toISOString();
      setItems((previous) =>
        previous.map((item) =>
          item.id === id && !item.read_at ? { ...item, read_at: readAt } : item,
        ),
      );
      setUnreadCount((count) => Math.max(0, count - 1));
    } catch (markError) {
      if (!mountedRef.current || isAbortError(markError)) return;
      setActionError(describeError(markError).message);
    } finally {
      markingRef.current.delete(id);
      if (mountedRef.current) setMarkingIds(new Set(markingRef.current));
    }
  }, []);

  const markAllRead = useCallback(async (): Promise<void> => {
    if (!canMarkReadRef.current || markingAllRef.current) return;
    markingAllRef.current = true;
    setMarkingAll(true);
    setActionError(null);
    try {
      const response = await api.listNotifications({ limit: 100, unreadOnly: true });
      const pending = (Array.isArray(response.items) ? response.items.filter(isNotification) : []).filter(
        (item) => !item.read_at && !markingRef.current.has(item.id),
      );
      let failed = 0;
      let unauthorized = false;
      for (const item of pending) {
        markingRef.current.add(item.id);
        setMarkingIds(new Set(markingRef.current));
        try {
          await api.markNotificationRead(item.id);
        } catch (markError) {
          if (isApiError(markError) && markError.status === 401) {
            unauthorized = true;
            markingRef.current.delete(item.id);
            break;
          }
          failed += 1;
        } finally {
          markingRef.current.delete(item.id);
        }
      }
      if (!mountedRef.current || unauthorized) return;
      setMarkingIds(new Set(markingRef.current));
      await refresh({ silent: true });
      if (mountedRef.current && failed > 0) {
        setActionError(`有 ${failed} 条通知标记失败，请稍后重试。`);
      }
    } catch (markError) {
      if (!mountedRef.current || isAbortError(markError)) return;
      setActionError(describeError(markError).message);
    } finally {
      markingAllRef.current = false;
      if (mountedRef.current) {
        setMarkingAll(false);
        setMarkingIds(new Set(markingRef.current));
      }
    }
  }, [refresh]);

  const clearActionError = useCallback(() => setActionError(null), []);

  const value = useMemo<NotificationsContextValue>(
    () => ({
      items,
      unreadCount,
      loading,
      refreshing,
      error,
      lastUpdatedAt,
      markingIds,
      markingAll,
      actionError,
      canMarkRead,
      available,
      refresh,
      markRead,
      markAllRead,
      clearActionError,
    }),
    [
      items,
      unreadCount,
      loading,
      refreshing,
      error,
      lastUpdatedAt,
      markingIds,
      markingAll,
      actionError,
      canMarkRead,
      available,
      refresh,
      markRead,
      markAllRead,
      clearActionError,
    ],
  );

  return <NotificationsContext.Provider value={value}>{children}</NotificationsContext.Provider>;
}

// eslint-disable-next-line react-refresh/only-export-components
export function useNotifications(): NotificationsContextValue {
  const context = useContext(NotificationsContext);
  if (!context) {
    throw new Error('useNotifications 必须在 NotificationsProvider 内使用');
  }
  return context;
}
