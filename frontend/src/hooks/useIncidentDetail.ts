import { useCallback, useEffect, useRef, useState } from 'react';
import * as api from '../api/endpoints';
import { isAbortError, isApiError } from '../api/http';
import type { IncidentDetail, ReportView, TimelineItem } from '../api/types';
import { isActiveRunStatus } from '../lib/labels';

/** 进行中调查的轮询间隔（毫秒）。 */
export const INCIDENT_POLL_MS = 3000;
/** 追问被接受后，若新运行尚未出现在最新详情中，最多继续轮询的时长。 */
export const PENDING_RUN_WATCH_MS = 30_000;

interface PendingWatch {
  runId: string | null;
  previousRunId: string | null;
}

interface LoadResult {
  detail: IncidentDetail;
  timelineItems: TimelineItem[] | null;
  timelineError: unknown;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function isFatalError(error: unknown): boolean {
  if (!isApiError(error)) return false;
  return error.status === 401 || error.status === 403 || error.status === 404;
}

function isTerminalWithReportCandidate(detail: IncidentDetail): boolean {
  const status = detail.latest_run?.status ?? '';
  return status === 'completed' || status === 'evidence_insufficient';
}

async function fetchIncidentBundle(
  incidentId: string,
  signal: AbortSignal,
): Promise<LoadResult> {
  const [detailResult, timelineResult] = await Promise.allSettled([
    api.getIncident(incidentId, signal),
    api.getTimeline(incidentId, signal),
  ]);
  if (detailResult.status === 'rejected') {
    throw detailResult.reason;
  }
  let detail = detailResult.value;

  // 详情里可能暂未附带报告：若运行已到终态且可产出报告，单独探测 /report。
  // 404（REPORT_NOT_AVAILABLE）等失败不影响事件详情展示。
  if (!detail.report && isTerminalWithReportCandidate(detail)) {
    try {
      const report = await api.getReport(incidentId, signal);
      if (isRecord(report)) {
        detail = { ...detail, report: report as unknown as ReportView };
      }
    } catch (reportError) {
      if (isAbortError(reportError)) throw reportError;
    }
  }

  let timelineItems: TimelineItem[] | null = null;
  let timelineError: unknown = null;
  if (timelineResult.status === 'fulfilled') {
    const rawItems = timelineResult.value?.items;
    timelineItems = Array.isArray(rawItems)
      ? rawItems.filter(
          (item): item is TimelineItem =>
            isRecord(item) && typeof item.id === 'string' && item.id !== '',
        )
      : [];
  } else {
    timelineError = timelineResult.reason;
  }

  return { detail, timelineItems, timelineError };
}

export interface UseIncidentDetailResult {
  incident: IncidentDetail | null;
  timeline: TimelineItem[];
  loading: boolean;
  error: unknown;
  timelineLoading: boolean;
  timelineError: unknown;
  refreshing: boolean;
  refreshError: unknown;
  lastUpdatedAt: number | null;
  polling: boolean;
  /** 手动/轮询刷新；静默刷新（轮询）不显示整页加载态。 */
  reload: (options?: { silent?: boolean }) => Promise<void>;
  retryTimeline: () => void;
  /** 追问 202 接受后调用：把新 run 纳入轮询，直到它出现在最新详情中。 */
  notifyAskAccepted: (runId: string | null | undefined) => void;
}

/**
 * 事件详情数据加载：
 * - 并行加载详情与时间线；终态但缺报告时回退调用 GET /report；
 * - latest_run 为 queued/running（或追问刚被接受）时每 3 秒静默轮询；
 * - 手动刷新保留已有内容，轮询失败不清空页面；403/404 转为页面级错误；
 * - 卸载/切换事件时清理定时器与在途请求。
 */
export function useIncidentDetail(incidentId: string): UseIncidentDetailResult {
  const [incident, setIncident] = useState<IncidentDetail | null>(null);
  const [timeline, setTimeline] = useState<TimelineItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<unknown>(null);
  const [timelineLoading, setTimelineLoading] = useState(true);
  const [timelineError, setTimelineError] = useState<unknown>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [refreshError, setRefreshError] = useState<unknown>(null);
  const [lastUpdatedAt, setLastUpdatedAt] = useState<number | null>(null);
  const [pendingWatch, setPendingWatch] = useState<PendingWatch | null>(null);

  const mountedRef = useRef(true);
  const incidentRef = useRef<IncidentDetail | null>(null);
  incidentRef.current = incident;
  const pendingWatchRef = useRef<PendingWatch | null>(null);
  pendingWatchRef.current = pendingWatch;
  const abortRef = useRef<AbortController | null>(null);
  const requestSeqRef = useRef(0);
  const pendingTimerRef = useRef<number | null>(null);
  const timelineSeqRef = useRef(0);

  const clearPendingTimer = useCallback(() => {
    if (pendingTimerRef.current !== null) {
      window.clearTimeout(pendingTimerRef.current);
      pendingTimerRef.current = null;
    }
  }, []);

  const clearPendingWatch = useCallback(() => {
    clearPendingTimer();
    if (pendingWatchRef.current !== null) {
      pendingWatchRef.current = null;
      setPendingWatch(null);
    }
  }, [clearPendingTimer]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      abortRef.current?.abort();
      clearPendingTimer();
      requestSeqRef.current += 1;
      timelineSeqRef.current += 1;
    };
  }, [clearPendingTimer]);

  const performLoad = useCallback(
    async (mode: 'initial' | 'manual' | 'silent'): Promise<void> => {
      // 路由缺少事件标识时不发请求，由页面展示“未找到”状态。
      if (incidentId.trim() === '') {
        setLoading(false);
        setTimelineLoading(false);
        setRefreshing(false);
        clearPendingWatch();
        return;
      }
      const requestId = requestSeqRef.current + 1;
      requestSeqRef.current = requestId;
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;

      if (mode === 'initial') {
        setLoading(true);
        setError(null);
        setTimelineError(null);
        setTimelineLoading(true);
      } else if (mode === 'manual') {
        setRefreshing(true);
        setRefreshError(null);
      }

      try {
        const result = await fetchIncidentBundle(incidentId, controller.signal);
        if (!mountedRef.current || requestId !== requestSeqRef.current) return;

        setIncident(result.detail);
        setError(null);
        setRefreshError(null);
        setLastUpdatedAt(Date.now());
        if (mode === 'initial') setLoading(false);

        if (result.timelineError) {
          if (!isAbortError(result.timelineError)) setTimelineError(result.timelineError);
        } else if (result.timelineItems) {
          setTimeline(result.timelineItems);
          setTimelineError(null);
        }
        setTimelineLoading(false);

        // 新运行已出现在最新详情中：结束“等待新运行”的额外轮询。
        const pending = pendingWatchRef.current;
        if (pending) {
          const currentRun = result.detail.latest_run ?? null;
          const currentRunId = currentRun?.id ?? null;
          if (
            currentRunId === pending.runId ||
            currentRunId !== pending.previousRunId ||
            isActiveRunStatus(currentRun?.status)
          ) {
            clearPendingWatch();
          }
        }
      } catch (loadError) {
        if (!mountedRef.current || requestId !== requestSeqRef.current || isAbortError(loadError)) {
          return;
        }
        if (mode === 'initial') {
          setError(loadError);
          setLoading(false);
          setTimelineLoading(false);
          clearPendingWatch();
          return;
        }
        if (isFatalError(loadError)) {
          setIncident(null);
          setError(loadError);
          setLoading(false);
          clearPendingWatch();
          return;
        }
        if (incidentRef.current === null) {
          setError(loadError);
          setLoading(false);
        } else {
          setRefreshError(loadError);
        }
      } finally {
        if (mountedRef.current && requestId === requestSeqRef.current) {
          setRefreshing(false);
        }
      }
    },
    [incidentId, clearPendingWatch],
  );

  const reload = useCallback(
    async (options?: { silent?: boolean }): Promise<void> => {
      const mode = options?.silent ? 'silent' : incidentRef.current === null ? 'initial' : 'manual';
      await performLoad(mode);
    },
    [performLoad],
  );

  // 切换事件时重置状态并执行首轮加载；卸载时中止在途请求。
  useEffect(() => {
    requestSeqRef.current += 1;
    abortRef.current?.abort();
    clearPendingTimer();
    pendingWatchRef.current = null;
    setPendingWatch(null);
    setIncident(null);
    setTimeline([]);
    setError(null);
    setRefreshError(null);
    setTimelineError(null);
    setTimelineLoading(true);
    setLastUpdatedAt(null);
    setRefreshing(false);
    void performLoad('initial');
    return () => {
      abortRef.current?.abort();
    };
  }, [performLoad, clearPendingTimer]);

  const retryTimeline = useCallback(() => {
    const seq = timelineSeqRef.current + 1;
    timelineSeqRef.current = seq;
    setTimelineLoading(true);
    setTimelineError(null);
    api
      .getTimeline(incidentId)
      .then((response) => {
        if (!mountedRef.current || seq !== timelineSeqRef.current) return;
        const rawItems = response?.items;
        setTimeline(
          Array.isArray(rawItems)
            ? rawItems.filter(
                (item): item is TimelineItem =>
                  isRecord(item) && typeof item.id === 'string' && item.id !== '',
              )
            : [],
        );
        setTimelineError(null);
      })
      .catch((timelineLoadError: unknown) => {
        if (!mountedRef.current || seq !== timelineSeqRef.current) return;
        if (isAbortError(timelineLoadError)) return;
        setTimelineError(timelineLoadError);
      })
      .finally(() => {
        if (mountedRef.current && seq === timelineSeqRef.current) setTimelineLoading(false);
      });
  }, [incidentId]);

  const notifyAskAccepted = useCallback(
    (runId: string | null | undefined) => {
      const previousRunId = incidentRef.current?.latest_run?.id ?? null;
      const next: PendingWatch = { runId: runId ?? null, previousRunId };
      pendingWatchRef.current = next;
      setPendingWatch(next);
      clearPendingTimer();
      pendingTimerRef.current = window.setTimeout(() => {
        pendingTimerRef.current = null;
        if (!mountedRef.current) return;
        pendingWatchRef.current = null;
        setPendingWatch(null);
      }, PENDING_RUN_WATCH_MS);
    },
    [clearPendingTimer],
  );

  const runActive = isActiveRunStatus(incident?.latest_run?.status);
  const polling = runActive || pendingWatch !== null;

  useEffect(() => {
    if (!polling) return;
    const tick = () => {
      if (document.visibilityState !== 'hidden') {
        void performLoad('silent');
      }
    };
    const timer = window.setInterval(tick, INCIDENT_POLL_MS);
    const onVisibility = () => {
      if (document.visibilityState === 'visible') {
        void performLoad('silent');
      }
    };
    document.addEventListener('visibilitychange', onVisibility);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', onVisibility);
    };
  }, [polling, performLoad]);

  return {
    incident,
    timeline,
    loading,
    error,
    timelineLoading,
    timelineError,
    refreshing,
    refreshError,
    lastUpdatedAt,
    polling,
    reload,
    retryTimeline,
    notifyAskAccepted,
  };
}
