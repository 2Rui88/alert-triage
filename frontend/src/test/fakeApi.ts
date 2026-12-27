import { vi } from 'vitest';
import type {
  AuthConfig,
  EvidenceDetail,
  IncidentDetail,
  NotificationView,
  ReportView,
  RunView,
  SessionView,
  TimelineItem,
} from '../api/types';

/* -------------------------------------------------------------------------- */
/* 测试用数据工厂                                                              */
/* -------------------------------------------------------------------------- */

const READ_PERMISSIONS = ['incidents:read', 'notifications:read', 'notifications:mark_read'];
const RESPONDER_PERMISSIONS = [
  ...READ_PERMISSIONS,
  'incidents:create_manual',
  'incidents:ask',
  'incidents:feedback',
  'tools:invoke',
];
const ADMIN_PERMISSIONS = [...RESPONDER_PERMISSIONS, 'audit:read', 'admin:tools:read'];

const ROLE_PERMISSIONS: Record<string, string[]> = {
  viewer: READ_PERMISSIONS,
  responder: RESPONDER_PERMISSIONS,
  admin: ADMIN_PERMISSIONS,
};

const ROLE_NAMES: Record<string, string> = {
  viewer: '只读观察者（开发）',
  responder: '值班开发（开发）',
  admin: '平台管理员（开发）',
};

/** 测试用会话：默认 responder（具备追问/反馈权限）；可传 role 切换权限矩阵。 */
export function makeSession(role: 'viewer' | 'responder' | 'admin' = 'responder'): SessionView {
  return {
    user: {
      id: `dev-${role}`,
      display_name: ROLE_NAMES[role] ?? role,
      email: `dev-${role}@example.invalid`,
      tenant_id: 'default',
      roles: [role],
      permissions: ROLE_PERMISSIONS[role] ?? READ_PERMISSIONS,
      allowed_services: null,
    },
    csrf_token: `csrf-${role}-token`,
    expires_at: '2099-01-01T00:00:00Z',
  };
}

export const DEV_AUTH_CONFIG: AuthConfig = {
  mode: 'dev',
  oidc_enabled: false,
  dev_users: [
    { id: 'dev-viewer', display_name: '只读观察者（开发）', roles: ['viewer'] },
    { id: 'dev-responder', display_name: '值班开发（开发）', roles: ['responder'] },
    { id: 'dev-admin', display_name: '平台管理员（开发）', roles: ['admin'] },
  ],
};

export const OIDC_AUTH_CONFIG: AuthConfig = {
  mode: 'oidc',
  oidc_enabled: true,
  dev_users: [],
};

export const INCIDENT_ID = 'inc-001';
export const INCIDENT_NUMBER = 'INC-20261219-0001';
export const REPORT_ID = 'rep-001';
export const RUN_ID = 'run-001';

export const evidenceRefs = [
  {
    evidence_id: 'ev-001',
    source_system: 'logs',
    tool_name: 'logs.search',
    resource: 'loki://production/payment-service',
    version: 'v1',
    observed_at: '2026-12-19T14:06:00Z',
    is_cached: false,
    is_stale: false,
    is_simulated: true,
    degraded: false,
    excerpt: '连接池等待队列持续增长，获取连接超时。',
  },
  {
    evidence_id: 'ev-002',
    source_system: 'git',
    tool_name: 'git.log',
    resource: 'git://payment-service',
    version: 'abc1234',
    observed_at: '2026-12-19T14:06:30Z',
    is_cached: false,
    is_stale: false,
    is_simulated: false,
    degraded: false,
    excerpt: '最近一次变更仅涉及文案，未调整连接池配置。',
  },
];

export function makeTriage(overrides: Record<string, unknown> = {}) {
  return {
    request_type: 'troubleshooting',
    complexity: 'c2',
    risk: 'r1',
    scenario: 'db_connection_pool',
    confidence: 0.86,
    reasons: ['告警涉及数据库连接超时', '需要跨日志与代码检索确认'],
    matched_rules: ['rule-db-pool', 'rule-c2-default'],
    requires_clarification: false,
    requires_human_approval: false,
    write_intent: false,
    classifier_used: false,
    classifier_degraded: false,
    execution_permitted: false,
    ...overrides,
  };
}

export function makeRun(overrides: Record<string, unknown> = {}): RunView {
  return {
    id: RUN_ID,
    kind: 'initial',
    status: 'completed',
    request_text: '请排查 payment-service 5xx 激增的原因',
    complexity: 'c2',
    handler: 'handlers.c2',
    created_at: '2026-12-19T14:01:10Z',
    started_at: '2026-12-19T14:01:12Z',
    finished_at: '2026-12-19T14:08:20Z',
    error_code: null,
    error_message: null,
    clarification_message: null,
    stop_reason: 'report_submitted',
    trace_id: 'trace-001',
    attempt: 1,
    usage: { tool_calls: 5, model_calls: 3 },
    triage: makeTriage(),
    ...overrides,
  } as RunView;
}

export function makeReport(overrides: Partial<ReportView> = {}): ReportView {
  return {
    id: REPORT_ID,
    incident_id: INCIDENT_ID,
    run_id: RUN_ID,
    status: 'highly_suspected',
    summary: 'payment-service 在 14:02–14:07 出现 5xx 激增，现有证据指向数据库连接池耗尽。',
    conclusion: '高度怀疑数据库连接池耗尽导致请求超时；现有日志与变更记录支持该判断，但尚不能确认连接泄漏的根因。',
    causal_chain: [
      { claim: '连接池等待队列持续增长，应用获取连接超时，进而返回 5xx。', evidence_ids: ['ev-001'] },
    ],
    exclusions: [{ candidate: '近期配置变更导致连接池缩小', reason: '最近变更仅涉及文案，未调整连接池配置。', evidence_ids: ['ev-002'] }],
    unconfirmed: ['是否由连接泄漏引起尚未确认。'],
    next_steps: ['检查连接池配置与连接释放逻辑，核对最大连接数。'],
    limitations: ['仅覆盖 14:00–14:10 时间窗，未覆盖更早时段的连接增长趋势。'],
    evidence_refs: evidenceRefs,
    validator: { version: '1.0.0', warnings: [] },
    generated_by: { model: 'development-fixture-model', prompt_version: 'report-v1' },
    created_at: '2026-12-19T14:08:20Z',
    ...overrides,
  };
}

export const incidentSummary = {
  id: INCIDENT_ID,
  incident_number: INCIDENT_NUMBER,
  title: 'payment-service 5xx 激增',
  description: '生产环境 payment-service 在 14:02 起 5xx 比例骤增，影响下单支付链路。',
  service: 'payment-service',
  environment: 'production',
  severity: 'critical',
  status: 'report_ready',
  source: 'prometheus',
  is_manual: false,
  is_simulated: false,
  alert_count: 3,
  first_seen_at: '2026-12-19T14:01:00Z',
  last_seen_at: '2026-12-19T14:05:00Z',
  created_at: '2026-12-19T14:01:05Z',
  updated_at: '2026-12-19T14:08:22Z',
  latest_run_id: RUN_ID,
  latest_report_status: 'highly_suspected',
};

export function makeIncidentDetail(overrides: Partial<IncidentDetail> = {}): IncidentDetail {
  return {
    ...incidentSummary,
    latest_run: makeRun(),
    report: makeReport(),
    clarification_message: null,
    ...overrides,
  };
}

/** 后端 `GET /incidents/{id}` 的嵌套响应形状：`{incident, latest_run, report}`。 */
export function detailResponse(detail: IncidentDetail) {
  const { latest_run, report, clarification_message: _clarification, ...incident } = detail;
  void _clarification;
  return { incident, latest_run: latest_run ?? null, report: report ?? null };
}

export function makeEvidenceDetail(evidenceId = 'ev-001'): EvidenceDetail {
  const base = evidenceRefs.find((item) => item.evidence_id === evidenceId) ?? evidenceRefs[0];
  return {
    ...base,
    evidence_id: evidenceId,
    content:
      '2026-12-19T14:04:12Z WARN HikariPool-1 - Connection is not available, request timed out after 30000ms (total=20, active=20, idle=0, waiting=37)',
    query: { service: 'payment-service', environment: 'production', since: '2026-12-19T14:00:00Z' },
    classification: 'internal',
    content_hash: 'sha256:4f8a2c1d9e7b6a5c4d3e2f1a0b9c8d7e6f5a4b3c2d1e0f9a8b7c6d5e4f3a2b1c',
    metadata: { line_count: 2, truncated: false },
    service: 'payment-service',
    environment: 'production',
    created_at: '2026-12-19T14:06:00Z',
  } as EvidenceDetail;
}

export function makeTimeline(): TimelineItem[] {
  return [
    {
      id: 'tl-003',
      occurred_at: '2026-12-19T14:08:20Z',
      action: 'report.published',
      title: '诊断报告已发布',
      actor_type: 'system',
      actor_id: 'worker',
      run_id: RUN_ID,
      evidence_ids: [],
      summary: '结论分级：高度怀疑',
    },
    {
      id: 'tl-002',
      occurred_at: '2026-12-19T14:06:10Z',
      action: 'tool.invoked',
      title: '已检索日志证据',
      actor_type: 'agent',
      actor_id: 'c2-handler',
      run_id: RUN_ID,
      evidence_ids: ['ev-001'],
      summary: 'logs.search 返回 2 条匹配',
    },
    {
      id: 'tl-001',
      occurred_at: '2026-12-19T14:01:05Z',
      action: 'incident.created',
      title: '事件已创建',
      actor_type: 'system',
      actor_id: 'system',
      run_id: null,
      evidence_ids: [],
      summary: '收到告警并创建事件',
    },
  ];
}

export function makeNotifications(): NotificationView[] {
  return [
    {
      id: 'ntf-001',
      incident_id: INCIDENT_ID,
      incident_number: INCIDENT_NUMBER,
      title: '诊断报告已生成',
      summary: 'payment-service 5xx 激增：高度怀疑数据库连接池耗尽。',
      status_label: '高度怀疑',
      created_at: '2026-12-19T14:08:30Z',
      read_at: null,
      link: `/incidents/${INCIDENT_ID}`,
    },
    {
      id: 'ntf-002',
      incident_id: 'inc-002',
      incident_number: 'INC-20261219-0002',
      title: '调查证据不足',
      summary: '另一个事件的调查未能收集到足够证据。',
      status_label: '证据不足',
      created_at: '2026-12-19T13:30:00Z',
      read_at: '2026-12-19T13:45:00Z',
      link: '/incidents/inc-002',
    },
  ];
}

/* -------------------------------------------------------------------------- */
/* 假 Fetch 后端                                                               */
/* -------------------------------------------------------------------------- */

export interface FakeResult {
  status?: number;
  body?: unknown;
  /** 原始文本响应（用于非法 JSON 等场景）；优先于 body。 */
  text?: string;
  headers?: Record<string, string>;
  /** 模拟慢响应；期间若 signal 中止则以 AbortError 拒绝。 */
  delayMs?: number;
}

export interface RecordedRequest {
  method: string;
  /** `/api/v1` 之后的路径，例如 `/incidents/inc-001`。 */
  path: string;
  url: URL;
  query: URLSearchParams;
  headers: Record<string, string>;
  body: unknown;
  rawBody?: string;
  signal: AbortSignal | null;
}

export type ApiHandler = (request: RecordedRequest) => FakeResult | undefined | Promise<FakeResult | undefined>;

export interface FetchHarness {
  calls: RecordedRequest[];
  find: (method: string, path: string) => RecordedRequest[];
  last: (method: string, path: string) => RecordedRequest | undefined;
  setHandler: (handler: ApiHandler) => void;
}

export function apiError(status: number, code: string, message: string, requestId: string | null = 'req-test'): FakeResult {
  return {
    status,
    body: { error: { code, message, request_id: requestId } },
  };
}

function toFakeResponse(result: FakeResult): Response {
  const status = result.status ?? 200;
  let text = '';
  if (result.text !== undefined) text = result.text;
  else if (result.body !== undefined && result.body !== null) text = JSON.stringify(result.body);
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: {
      get: (name: string) => {
        const entry = Object.entries(result.headers ?? {}).find(
          ([key]) => key.toLowerCase() === name.toLowerCase(),
        );
        return entry ? entry[1] : null;
      },
    },
    text: async () => text,
    json: async () => (text === '' ? null : JSON.parse(text)),
  } as unknown as Response;
}

/**
 * 用可控的假 fetch 替换全局 fetch，记录所有请求（含方法、路径、查询、头、JSON body）。
 * 未匹配的请求返回 404 `NO_FAKE_ROUTE`，便于测试尽早发现未预期的调用。
 */
export function installFetch(initialHandler: ApiHandler): FetchHarness {
  let handler = initialHandler;
  const calls: RecordedRequest[] = [];

  const fetchMock = vi.fn(async (input: RequestInfo | URL, init: RequestInit = {}) => {
    const rawUrl =
      typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
    const url = new URL(rawUrl, 'http://localhost');
    const method = (init.method ?? 'GET').toUpperCase();
    const headers: Record<string, string> = {};
    if (init.headers && !Array.isArray(init.headers) && !(init.headers instanceof Headers)) {
      for (const [key, value] of Object.entries(init.headers as Record<string, string>)) {
        headers[key.toLowerCase()] = value;
      }
    }
    const rawBody = typeof init.body === 'string' ? init.body : undefined;
    let body: unknown;
    if (rawBody !== undefined) {
      try {
        body = JSON.parse(rawBody);
      } catch {
        body = rawBody;
      }
    }
    const signal = init.signal ?? null;
    const record: RecordedRequest = {
      method,
      path: url.pathname.replace(/^\/api\/v1/, '') || '/',
      url,
      query: url.searchParams,
      headers,
      body,
      rawBody,
      signal,
    };
    calls.push(record);

    if (signal?.aborted) {
      throw Object.assign(new Error('The operation was aborted.'), { name: 'AbortError' });
    }

    const result = await handler(record);
    if (result === undefined) {
      return toFakeResponse(
        apiError(404, 'NO_FAKE_ROUTE', `No fake route for ${method} ${record.path}`, null),
      );
    }
    if (result.delayMs && result.delayMs > 0) {
      await new Promise<void>((resolve, reject) => {
        if (signal?.aborted) {
          reject(Object.assign(new Error('The operation was aborted.'), { name: 'AbortError' }));
          return;
        }
        const timer = setTimeout(resolve, result.delayMs);
        signal?.addEventListener(
          'abort',
          () => {
            clearTimeout(timer);
            reject(Object.assign(new Error('The operation was aborted.'), { name: 'AbortError' }));
          },
          { once: true },
        );
      });
    }
    return toFakeResponse(result);
  });

  vi.stubGlobal('fetch', fetchMock);

  return {
    calls,
    find: (method, path) =>
      calls.filter((item) => item.method === method.toUpperCase() && item.path === path),
    last: (method, path) =>
      [...calls].reverse().find((item) => item.method === method.toUpperCase() && item.path === path),
    setHandler: (next) => {
      handler = next;
    },
  };
}

/** 认证路由：`GET /auth/config` 与 `GET /auth/session`（session 为 null 时返回 401）。 */
export function authHandler(options: {
  session?: SessionView | null;
  config?: AuthConfig;
}): ApiHandler {
  const config = options.config ?? DEV_AUTH_CONFIG;
  const session = options.session === undefined ? makeSession('responder') : options.session;
  return (request) => {
    if (request.method === 'GET' && request.path === '/auth/config') {
      return { body: config };
    }
    if (request.method === 'GET' && request.path === '/auth/session') {
      if (session) return { body: session };
      return apiError(401, 'AUTHENTICATION_REQUIRED', 'Authentication is required', 'req-auth');
    }
    return undefined;
  };
}
