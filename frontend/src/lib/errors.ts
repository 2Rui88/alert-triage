import { ApiError, fallbackMessageForStatus, isApiError } from '../api/http';

export interface ErrorDescription {
  message: string;
  code: string | null;
  requestId: string | null;
  status: number | null;
}

/**
 * 把任意异常转成可读中文说明（不暴露堆栈）。
 * 服务端统一错误 envelope 中的 message 优先；缺省时按状态码给出安全 fallback。
 */
export function describeError(error: unknown): ErrorDescription {
  if (isApiError(error)) {
    const serverMessage = error.message && error.message.trim() !== '' ? error.message : null;
    return {
      message: serverMessage ?? fallbackMessageForStatus(error.status),
      code: error.code || null,
      requestId: error.requestId,
      status: error.status,
    };
  }
  if (error instanceof Error && error.name === 'AbortError') {
    return { message: '请求已取消。', code: null, requestId: null, status: null };
  }
  return {
    message: '操作未完成，请稍后重试。',
    code: null,
    requestId: null,
    status: null,
  };
}

export function errorMessage(error: unknown): string {
  return describeError(error).message;
}

export function isForbiddenError(error: unknown): boolean {
  return isApiError(error) && error.status === 403;
}

export function isNotFoundError(error: unknown): boolean {
  return isApiError(error) && error.status === 404;
}

export function isUnauthorizedError(error: unknown): boolean {
  return isApiError(error) && error.status === 401;
}

/** 把 ApiError 的 request_id / code 渲染为简短的排查提示。 */
export function errorTrace(error: unknown): string | null {
  if (!isApiError(error)) return null;
  const parts: string[] = [];
  if (error.code) parts.push(`错误码 ${error.code}`);
  if (error.requestId) parts.push(`请求 ID ${error.requestId}`);
  return parts.length > 0 ? parts.join(' · ') : null;
}

export { ApiError };
