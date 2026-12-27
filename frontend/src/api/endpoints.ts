import { ApiError, apiRequest } from './http';
import type {
  AskQuestionResponse,
  AuthConfig,
  EvidenceDetail,
  FeedbackPayload,
  FeedbackResponse,
  IncidentDetail,
  IncidentFilters,
  IncidentListResponse,
  NotificationListResponse,
  ReportView,
  SessionView,
  TimelineResponse,
} from './types';

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/* ------------------------------------------------------------------ */
/* 认证                                                                */
/* ------------------------------------------------------------------ */

export function getAuthConfig(signal?: AbortSignal): Promise<AuthConfig> {
  return apiRequest<AuthConfig>('/auth/config', { signal, handleUnauthorized: false });
}

export function getSession(signal?: AbortSignal): Promise<SessionView> {
  return apiRequest<SessionView>('/auth/session', { signal, handleUnauthorized: false });
}

export function devLogin(userId: string): Promise<SessionView> {
  return apiRequest<SessionView>('/auth/dev/login', {
    method: 'POST',
    body: { user_id: userId },
    csrf: false,
    handleUnauthorized: false,
  });
}

export function logout(): Promise<void> {
  return apiRequest<void>('/auth/logout', { method: 'POST' });
}

/* ------------------------------------------------------------------ */
/* 事件                                                                */
/* ------------------------------------------------------------------ */

export interface ListIncidentsParams extends IncidentFilters {
  limit?: number;
  cursor?: string;
}

export function listIncidents(
  params: ListIncidentsParams = {},
  signal?: AbortSignal,
): Promise<IncidentListResponse> {
  return apiRequest<IncidentListResponse>('/incidents', {
    query: {
      limit: params.limit,
      cursor: params.cursor,
      status: params.status,
      service: params.service,
      environment: params.environment,
      severity: params.severity,
    },
    signal,
  });
}

/**
 * 兼容两种详情响应形状：
 * - 当前 API 契约：`{ incident, latest_run, report }`（顶层为运行与报告）；
 * - 文档中的扁平形状：`{ ...summary, description, latest_run, report }`。
 *
 * 统一归一化为前端内部使用的 IncidentDetail。字段可能缺省或为 null。
 */
export function normalizeIncidentDetail(payload: unknown): IncidentDetail {
  if (!isRecord(payload)) {
    throw new ApiError({
      status: 200,
      code: 'INVALID_RESPONSE',
      message: '事件数据格式异常，请稍后重试。',
    });
  }
  const nested = isRecord(payload.incident) ? payload.incident : null;
  const base = nested ?? payload;
  if (typeof base.id !== 'string' || base.id === '') {
    throw new ApiError({
      status: 200,
      code: 'INVALID_RESPONSE',
      message: '事件数据缺少标识，请稍后重试。',
    });
  }

  const pickRun = (): IncidentDetail['latest_run'] => {
    const candidate = payload.latest_run !== undefined ? payload.latest_run : base.latest_run;
    return isRecord(candidate) ? (candidate as unknown as IncidentDetail['latest_run']) : null;
  };
  const pickReport = (): IncidentDetail['report'] => {
    const candidate = payload.report !== undefined ? payload.report : base.report;
    return isRecord(candidate) ? (candidate as unknown as ReportView) : null;
  };

  const latestRun = pickRun();
  const report = pickReport();
  const clarificationCandidate =
    typeof base.clarification_message === 'string'
      ? base.clarification_message
      : typeof payload.clarification_message === 'string'
        ? payload.clarification_message
        : null;

  return {
    ...(base as unknown as IncidentDetail),
    id: base.id,
    latest_run: latestRun,
    report,
    clarification_message: clarificationCandidate ?? latestRun?.clarification_message ?? null,
  };
}

export async function getIncident(id: string, signal?: AbortSignal): Promise<IncidentDetail> {
  const payload = await apiRequest<unknown>(`/incidents/${encodeURIComponent(id)}`, { signal });
  return normalizeIncidentDetail(payload);
}

export function getReport(incidentId: string, signal?: AbortSignal): Promise<ReportView> {
  return apiRequest<ReportView>(`/incidents/${encodeURIComponent(incidentId)}/report`, { signal });
}

export function getEvidence(
  incidentId: string,
  evidenceId: string,
  signal?: AbortSignal,
): Promise<EvidenceDetail> {
  return apiRequest<EvidenceDetail>(
    `/incidents/${encodeURIComponent(incidentId)}/evidence/${encodeURIComponent(evidenceId)}`,
    { signal },
  );
}

export function getTimeline(incidentId: string, signal?: AbortSignal): Promise<TimelineResponse> {
  return apiRequest<TimelineResponse>(`/incidents/${encodeURIComponent(incidentId)}/timeline`, {
    signal,
  });
}

export function askQuestion(
  incidentId: string,
  question: string,
  idempotencyKey: string,
): Promise<AskQuestionResponse> {
  return apiRequest<AskQuestionResponse>(`/incidents/${encodeURIComponent(incidentId)}/questions`, {
    method: 'POST',
    body: { question },
    headers: { 'Idempotency-Key': idempotencyKey },
  });
}

export function submitFeedback(
  incidentId: string,
  payload: FeedbackPayload,
): Promise<FeedbackResponse> {
  return apiRequest<FeedbackResponse>(`/incidents/${encodeURIComponent(incidentId)}/feedback`, {
    method: 'POST',
    body: payload,
  });
}

/* ------------------------------------------------------------------ */
/* 通知                                                                */
/* ------------------------------------------------------------------ */

export interface ListNotificationsParams {
  limit?: number;
  unreadOnly?: boolean;
}

export function listNotifications(
  params: ListNotificationsParams = {},
  signal?: AbortSignal,
): Promise<NotificationListResponse> {
  return apiRequest<NotificationListResponse>('/notifications', {
    query: {
      limit: params.limit,
      unread_only: params.unreadOnly === undefined ? undefined : params.unreadOnly,
    },
    signal,
  });
}

export function markNotificationRead(notificationId: string): Promise<void> {
  return apiRequest<void>(`/notifications/${encodeURIComponent(notificationId)}/read`, {
    method: 'POST',
  });
}
