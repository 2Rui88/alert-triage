/**
 * 轻量 Fetch API 客户端。
 *
 * 约定（docs/implementation-design.md §10–11）：
 * - 所有接口都在同源 `/api/v1` 下，使用 Cookie 会话（HttpOnly）。
 * - 除登录外，所有写请求自动附带 `X-CSRF-Token`（来自 SessionView.csrf_token）。
 * - 统一错误响应 `{ error: { code, message, request_id, details } }` 映射为 ApiError。
 * - 非登录接口返回 401 时触发全局会话失效处理器（由 AuthProvider 注册）。
 */

export const API_BASE = '/api/v1';

export type QueryValue = string | number | boolean | null | undefined;

export type HttpMethod = 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';

export interface ApiRequestOptions {
  method?: HttpMethod;
  query?: Record<string, QueryValue>;
  body?: unknown;
  headers?: Record<string, string>;
  signal?: AbortSignal;
  /** 是否在写请求上附加 X-CSRF-Token，默认 true；登录接口显式关闭。 */
  csrf?: boolean;
  /** 收到 401 时是否触发全局会话失效处理，默认 true；会话探测/登录接口关闭。 */
  handleUnauthorized?: boolean;
}

export interface ApiErrorInit {
  status: number;
  code: string;
  message: string;
  requestId?: string | null;
  details?: unknown;
}

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly requestId: string | null;
  readonly details: unknown;

  constructor(init: ApiErrorInit) {
    super(init.message);
    this.name = 'ApiError';
    this.status = init.status;
    this.code = init.code;
    this.requestId = init.requestId ?? null;
    this.details = init.details;
  }
}

export function isApiError(error: unknown): error is ApiError {
  return error instanceof ApiError;
}

export function isAbortError(error: unknown): boolean {
  if (typeof DOMException !== 'undefined' && error instanceof DOMException) {
    return error.name === 'AbortError';
  }
  return (
    typeof error === 'object' &&
    error !== null &&
    'name' in error &&
    (error as { name?: unknown }).name === 'AbortError'
  );
}

const STATUS_FALLBACK_MESSAGES: Record<number, string> = {
  400: '请求参数有误，请检查后重试。',
  401: '登录状态已失效，请重新登录。',
  403: '你没有权限访问该资源或执行该操作。',
  404: '请求的内容不存在或已不可用。',
  409: '当前状态不允许该操作，请刷新后重试。',
  422: '提交的内容未通过校验，请检查后重试。',
  429: '操作过于频繁，请稍后再试。',
};

export function fallbackMessageForStatus(status: number): string {
  const known = STATUS_FALLBACK_MESSAGES[status];
  if (known) return known;
  if (status >= 500) return '服务暂时不可用，请稍后重试。';
  if (status <= 0) return '无法连接到服务，请检查网络后重试。';
  return '请求未成功，请稍后重试。';
}

let csrfToken: string | null = null;
let unauthorizedHandler: (() => void) | null = null;

/** 由 AuthProvider 在登录/恢复会话后写入；退出登录时清空。 */
export function setCsrfToken(token: string | null): void {
  csrfToken = typeof token === 'string' && token.length > 0 ? token : null;
}

export function getCsrfToken(): string | null {
  return csrfToken;
}

/** 注册全局 401 处理器；返回清理函数。 */
export function setUnauthorizedHandler(handler: (() => void) | null): () => void {
  unauthorizedHandler = handler;
  return () => {
    if (unauthorizedHandler === handler) {
      unauthorizedHandler = null;
    }
  };
}

const UNSAFE_METHODS: ReadonlySet<HttpMethod> = new Set(['POST', 'PUT', 'PATCH', 'DELETE']);

export function buildQueryString(query?: Record<string, QueryValue>): string {
  if (!query) return '';
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value === undefined || value === null) continue;
    if (typeof value === 'string' && value.trim() === '') continue;
    search.set(key, String(value));
  }
  const serialized = search.toString();
  return serialized ? `?${serialized}` : '';
}

export function buildApiUrl(path: string, query?: Record<string, QueryValue>): string {
  const normalizedPath = path.startsWith('/') ? path : `/${path}`;
  return `${API_BASE}${normalizedPath}${buildQueryString(query)}`;
}

interface ParsedErrorBody {
  code?: string;
  message?: string;
  requestId?: string | null;
  details?: unknown;
  hasEnvelope: boolean;
}

function parseErrorBody(payload: unknown): ParsedErrorBody {
  if (typeof payload !== 'object' || payload === null) {
    return { hasEnvelope: false };
  }
  const envelope = (payload as { error?: unknown }).error;
  if (typeof envelope !== 'object' || envelope === null) {
    return { hasEnvelope: false };
  }
  const record = envelope as Record<string, unknown>;
  const parsed: ParsedErrorBody = { hasEnvelope: true };
  if (typeof record.code === 'string' && record.code.trim() !== '') parsed.code = record.code;
  if (typeof record.message === 'string' && record.message.trim() !== '') parsed.message = record.message;
  if (typeof record.request_id === 'string' && record.request_id !== '') parsed.requestId = record.request_id;
  else parsed.requestId = null;
  parsed.details = record.details;
  return parsed;
}

function readHeader(response: Response, name: string): string | null {
  // 测试环境/部分实现可能只提供 get()；保持容错。
  try {
    return response.headers.get(name);
  } catch {
    return null;
  }
}

export async function apiRequest<T>(path: string, options: ApiRequestOptions = {}): Promise<T> {
  const method = options.method ?? 'GET';
  const url = buildApiUrl(path, options.query);
  const headers: Record<string, string> = { Accept: 'application/json' };
  if (UNSAFE_METHODS.has(method) && options.csrf !== false && csrfToken) {
    headers['X-CSRF-Token'] = csrfToken;
  }
  if (options.headers) {
    for (const [key, value] of Object.entries(options.headers)) {
      headers[key] = value;
    }
  }

  let body: string | undefined;
  if (options.body !== undefined) {
    body = JSON.stringify(options.body);
    headers['Content-Type'] = 'application/json';
  }

  let response: Response;
  try {
    response = await fetch(url, {
      method,
      headers,
      body,
      credentials: 'same-origin',
      cache: 'no-store',
      signal: options.signal,
    });
  } catch (error) {
    if (isAbortError(error)) throw error;
    throw new ApiError({
      status: 0,
      code: 'NETWORK_ERROR',
      message: fallbackMessageForStatus(0),
    });
  }

  let text = '';
  try {
    text = await response.text();
  } catch (error) {
    if (isAbortError(error)) throw error;
    throw new ApiError({
      status: 0,
      code: 'NETWORK_ERROR',
      message: fallbackMessageForStatus(0),
    });
  }

  let payload: unknown;
  let parsedOk = false;
  if (text.trim() !== '') {
    try {
      payload = JSON.parse(text) as unknown;
      parsedOk = true;
    } catch {
      parsedOk = false;
    }
  }

  if (!response.ok) {
    const parsed = parseErrorBody(payload);
    const status = response.status;
    const requestId = parsed.requestId ?? readHeader(response, 'X-Request-ID');
    const error = new ApiError({
      status,
      code: parsed.code ?? `HTTP_${status}`,
      message: parsed.message ?? fallbackMessageForStatus(status),
      requestId,
      details: parsed.details,
    });
    if (status === 401 && options.handleUnauthorized !== false) {
      try {
        unauthorizedHandler?.();
      } catch (handlerError) {
        console.error('Unauthorized handler failed', handlerError);
      }
    }
    throw error;
  }

  if (response.status === 204 || text.trim() === '') {
    return undefined as T;
  }
  if (!parsedOk) {
    throw new ApiError({
      status: response.status,
      code: 'INVALID_RESPONSE',
      message: '服务返回了无法解析的数据，请稍后重试。',
      requestId: readHeader(response, 'X-Request-ID'),
    });
  }
  return payload as T;
}
