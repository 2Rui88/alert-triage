import { beforeEach, describe, expect, it, vi } from 'vitest';
import * as endpoints from './endpoints';
import {
  ApiError,
  apiRequest,
  buildApiUrl,
  buildQueryString,
  getCsrfToken,
  isAbortError,
  isApiError,
  setCsrfToken,
  setUnauthorizedHandler,
} from './http';
import type { IncidentDetail, SessionView } from './types';
import {
  apiError,
  authHandler,
  detailResponse,
  DEV_AUTH_CONFIG,
  INCIDENT_ID,
  installFetch,
  makeIncidentDetail,
  makeNotifications,
  makeReport,
  makeSession,
  makeTimeline,
  makeEvidenceDetail,
} from '../test/fakeApi';

beforeEach(() => {
  setCsrfToken(null);
});

/** 等待请求失败并断言为 ApiError，返回强类型错误对象供后续字段断言。 */
async function caught(promise: Promise<unknown>): Promise<ApiError> {
  const error = await promise.catch((err: unknown) => err);
  expect(error).toBeInstanceOf(ApiError);
  return error as ApiError;
}

describe('URL 与查询串构造', () => {
  it('buildQueryString 跳过 null/undefined/空白字符串，保留 0 与 false', () => {
    expect(
      buildQueryString({
        status: 'open',
        service: '   ',
        limit: 20,
        cursor: null,
        unread_only: false,
        zero: 0,
        empty: '',
      }),
    ).toBe('?status=open&limit=20&unread_only=false&zero=0');
    expect(buildQueryString({})).toBe('');
    expect(buildQueryString(undefined)).toBe('');
  });

  it('buildApiUrl 统一使用同源 /api/v1 前缀并编码参数', () => {
    expect(buildApiUrl('/incidents')).toBe('/api/v1/incidents');
    expect(buildApiUrl('incidents/abc')).toBe('/api/v1/incidents/abc');
    expect(buildApiUrl('/incidents', { service: 'payment service', limit: 20 })).toBe(
      '/api/v1/incidents?service=payment+service&limit=20',
    );
  });
});

describe('apiRequest：请求与 CSRF', () => {
  it('GET 请求携带 Accept，不带 CSRF 与 body', async () => {
    const harness = installFetch(() => ({ body: { ok: true } }));
    setCsrfToken('csrf-token');
    await expect(apiRequest('/ping')).resolves.toEqual({ ok: true });

    const call = harness.last('GET', '/ping');
    expect(call).toBeDefined();
    expect(call?.headers.accept).toBe('application/json');
    expect(call?.headers['x-csrf-token']).toBeUndefined();
    expect(call?.rawBody).toBeUndefined();
  });

  it('写请求在已设置 CSRF 时自动附带 X-CSRF-Token 与 JSON body', async () => {
    const harness = installFetch(() => ({ status: 201, body: { id: 'x' } }));
    setCsrfToken('csrf-123');
    await apiRequest('/incidents/x/feedback', {
      method: 'POST',
      body: { conclusion_correct: 'yes' },
    });

    const call = harness.last('POST', '/incidents/x/feedback');
    expect(call?.headers['x-csrf-token']).toBe('csrf-123');
    expect(call?.headers['content-type']).toBe('application/json');
    expect(call?.body).toEqual({ conclusion_correct: 'yes' });
  });

  it('csrf:false 的登录请求不附带 CSRF，即使模块中已有 token', async () => {
    const harness = installFetch(() => ({ body: makeSession('responder') }));
    setCsrfToken('stale-token');
    await endpoints.devLogin('dev-responder');
    const call = harness.last('POST', '/auth/dev/login');
    expect(call?.headers['x-csrf-token']).toBeUndefined();
    expect(call?.body).toEqual({ user_id: 'dev-responder' });
  });

  it('没有 CSRF token 时不发送空的 X-CSRF-Token 头', async () => {
    const harness = installFetch(() => ({ status: 204 }));
    await apiRequest('/auth/logout', { method: 'POST' });
    expect(harness.last('POST', '/auth/logout')?.headers['x-csrf-token']).toBeUndefined();
  });

  it('自定义头（Idempotency-Key）与 CSRF 同时发送', async () => {
    const harness = installFetch(() => ({ status: 202, body: { run_id: 'run-2', status: 'queued' } }));
    setCsrfToken('csrf-ask');
    await endpoints.askQuestion('inc-1', '补充检查连接池', 'idem-key-1');
    const call = harness.last('POST', '/incidents/inc-1/questions');
    expect(call?.headers['idempotency-key']).toBe('idem-key-1');
    expect(call?.headers['x-csrf-token']).toBe('csrf-ask');
    expect(call?.headers['content-type']).toBe('application/json');
    expect(call?.body).toEqual({ question: '补充检查连接池' });
  });
});

describe('apiRequest：错误映射', () => {
  it('把统一错误 envelope 映射为 ApiError（含 code / request_id / details）', async () => {
    installFetch(() => ({
      status: 403,
      body: {
        error: {
          code: 'FORBIDDEN',
          message: '缺少 incidents:ask 权限',
          request_id: 'req-403',
          details: { permission: 'incidents:ask' },
        },
      },
    }));
    const error = await caught(apiRequest('/incidents/x/questions', { method: 'POST' }));
    expect(isApiError(error)).toBe(true);
    expect(error).toMatchObject({
      status: 403,
      code: 'FORBIDDEN',
      message: '缺少 incidents:ask 权限',
      requestId: 'req-403',
      details: { permission: 'incidents:ask' },
    });
  });

  it('错误 envelope 缺字段时使用状态码 fallback 与 X-Request-ID 响应头', async () => {
    installFetch(() => ({
      status: 500,
      body: {},
      headers: { 'X-Request-ID': 'req-header-500' },
    }));
    const error = await caught(apiRequest('/boom'));
    expect(error.status).toBe(500);
    expect(error.code).toBe('HTTP_500');
    expect(error.message).toBe('服务暂时不可用，请稍后重试。');
    expect(error.requestId).toBe('req-header-500');
  });

  it('非 JSON 错误响应仍按状态码给出安全文案', async () => {
    installFetch(() => ({ status: 502, text: '<html>bad gateway</html>' }));
    const error = await caught(apiRequest('/boom'));
    expect(error.status).toBe(502);
    expect(error.message).toBe('服务暂时不可用，请稍后重试。');
  });

  it('网络异常映射为 status=0 / NETWORK_ERROR', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => {
        throw new TypeError('Failed to fetch');
      }),
    );
    const error = await caught(apiRequest('/ping'));
    expect(error).toMatchObject({ status: 0, code: 'NETWORK_ERROR' });
  });

  it('中止请求会原样抛出 AbortError，而不是映射为网络错误', async () => {
    installFetch(() => ({ body: { late: true }, delayMs: 500 }));
    const controller = new AbortController();
    const pending = apiRequest('/slow', { signal: controller.signal });
    controller.abort();
    const error = await pending.catch((err) => err);
    expect(isApiError(error)).toBe(false);
    expect(isAbortError(error)).toBe(true);
  });
});

describe('apiRequest：401 会话失效处理', () => {
  it('默认在 401 时调用全局处理器', async () => {
    installFetch(() => apiError(401, 'AUTHENTICATION_REQUIRED', 'Authentication is required'));
    const handler = vi.fn();
    const cleanup = setUnauthorizedHandler(handler);
    await expect(apiRequest('/incidents')).rejects.toMatchObject({ status: 401 });
    expect(handler).toHaveBeenCalledTimes(1);
    cleanup();
  });

  it('handleUnauthorized:false 时不触发处理器（会话探测/登录）', async () => {
    installFetch(authHandler({ session: null }));
    const handler = vi.fn();
    const cleanup = setUnauthorizedHandler(handler);
    await expect(endpoints.getSession()).rejects.toMatchObject({ status: 401 });
    await expect(endpoints.getAuthConfig()).resolves.toEqual(DEV_AUTH_CONFIG);
    expect(handler).not.toHaveBeenCalled();
    cleanup();
  });

  it('403 不会触发 401 处理器', async () => {
    installFetch(() => apiError(403, 'FORBIDDEN', '没有权限'));
    const handler = vi.fn();
    const cleanup = setUnauthorizedHandler(handler);
    await expect(apiRequest('/incidents')).rejects.toMatchObject({ status: 403 });
    expect(handler).not.toHaveBeenCalled();
    cleanup();
  });

  it('setUnauthorizedHandler 返回的清理函数只清除自己的处理器', async () => {
    installFetch(() => apiError(401, 'AUTHENTICATION_REQUIRED', 'Authentication is required'));
    const first = vi.fn();
    const second = vi.fn();
    const cleanupFirst = setUnauthorizedHandler(first);
    setUnauthorizedHandler(second);
    cleanupFirst();
    await expect(apiRequest('/incidents')).rejects.toMatchObject({ status: 401 });
    expect(first).not.toHaveBeenCalled();
    expect(second).toHaveBeenCalledTimes(1);
  });
});

describe('apiRequest：响应解析', () => {
  it('204 或空 body 返回 undefined', async () => {
    installFetch(() => ({ status: 204 }));
    await expect(apiRequest('/auth/logout', { method: 'POST' })).resolves.toBeUndefined();
  });

  it('2xx 但 body 不是 JSON 时抛出 INVALID_RESPONSE', async () => {
    installFetch(() => ({ status: 200, text: 'not-json' }));
    const error = await apiRequest('/incidents').catch((err) => err);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ status: 200, code: 'INVALID_RESPONSE' });
  });
});

describe('endpoints：与后端契约对齐', () => {
  it('getAuthConfig / getSession 走公开认证接口', async () => {
    const harness = installFetch(authHandler({ session: makeSession('viewer') }));
    await expect(endpoints.getAuthConfig()).resolves.toEqual(DEV_AUTH_CONFIG);
    const session = await endpoints.getSession();
    expect(session.user.roles).toEqual(['viewer']);
    expect(harness.calls.map((call) => call.path)).toEqual(['/auth/config', '/auth/session']);
  });

  it('listIncidents 只发送非空筛选与分页参数', async () => {
    const harness = installFetch(() => ({
      body: { items: [], next_cursor: 'cursor-2' },
    }));
    const result = await endpoints.listIncidents({
      limit: 20,
      cursor: 'cursor-1',
      status: 'report_ready',
      service: 'payment-service',
      environment: '',
      severity: 'critical',
    });
    expect(result.next_cursor).toBe('cursor-2');
    const call = harness.last('GET', '/incidents');
    expect(call?.query.get('limit')).toBe('20');
    expect(call?.query.get('cursor')).toBe('cursor-1');
    expect(call?.query.get('status')).toBe('report_ready');
    expect(call?.query.get('service')).toBe('payment-service');
    expect(call?.query.get('severity')).toBe('critical');
    expect(call?.query.has('environment')).toBe(false);
  });

  it('getIncident 归一化后端的嵌套详情形状 {incident, latest_run, report}', async () => {
    const detail = makeIncidentDetail();
    const harness = installFetch(() => ({ body: detailResponse(detail) }));
    const result = await endpoints.getIncident(INCIDENT_ID);
    expect(harness.last('GET', `/incidents/${INCIDENT_ID}`)).toBeDefined();
    expect(result.id).toBe(INCIDENT_ID);
    expect(result.title).toBe(detail.title);
    expect(result.description).toBe(detail.description);
    expect(result.latest_run?.id).toBe('run-001');
    expect(result.report?.id).toBe('rep-001');
    expect(result.latest_run?.triage).toMatchObject({ complexity: 'c2', scenario: 'db_connection_pool' });
  });

  it('getIncident 同时兼容文档中的扁平详情形状', async () => {
    const detail = makeIncidentDetail({
      report: makeReport({ id: 'rep-flat' }),
      latest_run: null,
      clarification_message: '请补充故障时间段',
    });
    installFetch(() => ({ body: detail }));
    const result = await endpoints.getIncident(INCIDENT_ID);
    expect(result.id).toBe(INCIDENT_ID);
    expect(result.report?.id).toBe('rep-flat');
    expect(result.latest_run).toBeNull();
    expect(result.clarification_message).toBe('请补充故障时间段');
  });

  it('getIncident 对缺少 id 的异常响应抛出 INVALID_RESPONSE', async () => {
    installFetch(() => ({ body: { incident: { title: '无 id' } } }));
    await expect(endpoints.getIncident('x')).rejects.toMatchObject({
      code: 'INVALID_RESPONSE',
    });
  });

  it('getIncident 对非对象响应抛出 INVALID_RESPONSE', async () => {
    installFetch(() => ({ body: ['not', 'an', 'object'] }));
    await expect(endpoints.getIncident('x')).rejects.toMatchObject({
      code: 'INVALID_RESPONSE',
    });
  });

  it('getReport / getEvidence / getTimeline 使用事件范围路径并正确编码', async () => {
    const harness = installFetch((request) => {
      if (request.path.endsWith('/report')) return { body: makeReport() };
      if (request.path.includes('/evidence/')) return { body: makeEvidenceDetail('ev-001') };
      if (request.path.endsWith('/timeline')) return { body: { items: makeTimeline() } };
      return undefined;
    });
    await expect(endpoints.getReport('inc/001')).resolves.toMatchObject({ id: 'rep-001' });
    await expect(endpoints.getEvidence('inc/001', 'ev/001')).resolves.toMatchObject({
      evidence_id: 'ev-001',
    });
    await expect(endpoints.getTimeline('inc/001')).resolves.toMatchObject({ items: expect.any(Array) });
    expect(harness.find('GET', '/incidents/inc%2F001/report')).toHaveLength(1);
    expect(harness.find('GET', '/incidents/inc%2F001/evidence/ev%2F001')).toHaveLength(1);
    expect(harness.find('GET', '/incidents/inc%2F001/timeline')).toHaveLength(1);
  });

  it('listNotifications 将 unreadOnly 映射为 unread_only 查询参数', async () => {
    const harness = installFetch(() => ({ body: { items: makeNotifications(), unread_count: 1 } }));
    const result = await endpoints.listNotifications({ limit: 20, unreadOnly: true });
    expect(result.unread_count).toBe(1);
    const call = harness.last('GET', '/notifications');
    expect(call?.query.get('limit')).toBe('20');
    expect(call?.query.get('unread_only')).toBe('true');
  });

  it('markNotificationRead 为 POST 且携带 CSRF', async () => {
    const harness = installFetch(() => ({ status: 204 }));
    setCsrfToken('csrf-mark');
    await endpoints.markNotificationRead('ntf/001');
    const call = harness.last('POST', '/notifications/ntf%2F001/read');
    expect(call).toBeDefined();
    expect(call?.headers['x-csrf-token']).toBe('csrf-mark');
  });

  it('submitFeedback 发送契约要求的字段', async () => {
    const harness = installFetch(() => ({ status: 201, body: { id: 'fb-1' } }));
    setCsrfToken('csrf-fb');
    const response = await endpoints.submitFeedback('inc-1', {
      report_id: 'rep-1',
      conclusion_correct: 'yes',
      evidence_useful: 'unsure',
      comment: '希望补充连接池指标',
    });
    expect(response.id).toBe('fb-1');
    const call = harness.last('POST', '/incidents/inc-1/feedback');
    expect(call?.body).toEqual({
      report_id: 'rep-1',
      conclusion_correct: 'yes',
      evidence_useful: 'unsure',
      comment: '希望补充连接池指标',
    });
    expect(call?.headers['x-csrf-token']).toBe('csrf-fb');
  });

  it('getCsrfToken 反映 setCsrfToken 的最新值', () => {
    setCsrfToken('abc');
    expect(getCsrfToken()).toBe('abc');
    setCsrfToken('');
    expect(getCsrfToken()).toBeNull();
  });

  it('会话视图类型可用于测试断言（防止类型漂移）', () => {
    const session: SessionView = makeSession('admin');
    expect(session.user.permissions).toContain('audit:read');
    const detail: IncidentDetail = makeIncidentDetail();
    expect(detail.report?.status).toBe('highly_suspected');
  });
});
